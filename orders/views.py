import logging
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from catalog.models import Coverage, Exam, Price
from routing import planner

from . import jobs, services, slots
from .calendar import visit_ics
from .forms import BookingForm, OrderDetailsForm, OrderUploadForm
from .notify import send_booking_confirmation
from .matching import CatalogIndex, normalize
from .models import Order
from .search import suggest_exams

logger = logging.getLogger(__name__)


def _lab(request):
    if request.lab is None:
        raise Http404("Lab not found")
    return request.lab


def _order(request, public_id):
    return get_object_or_404(Order, public_id=public_id, lab=_lab(request))


SERVICE_MENU_MAX = 40


def _service_menu(order, lines):
    """The whole service list by category, ticked where the order has it. None when it's too long to show at once."""
    exams = list(Exam.objects.filter(lab=order.lab, active=True).order_by("id")[:SERVICE_MENU_MAX + 1])
    if len(exams) > SERVICE_MENU_MAX:
        return None
    by_exam = {line.exam_id: line for line in lines if line.exam_id}
    prices = services.display_prices(order.lab, order.coverage, exams)
    groups = {}
    for exam in exams:
        price, price_from = prices.get(exam.pk, (None, False))
        line = by_exam.get(exam.pk)
        groups.setdefault(exam.category or order.lab.vocab.items_cap, []).append(
            {"exam": exam, "line": line, "selected": bool(line and line.selected),
             "price_clp": price, "price_from": price_from})
    for items in groups.values():
        items.sort(key=lambda item: (item["price_clp"] is None, item["price_clp"] or 0, item["exam"].name))
    return groups


def _lines_context(order):
    lines = list(order.lines.select_related("exam"))
    ids = {c["exam_id"] for line in lines for c in line.candidates}
    exams = Exam.objects.in_bulk(ids)
    for line in lines:
        line.suggestions = [exams[c["exam_id"]] for c in line.candidates if c["exam_id"] in exams]
        line.show_source = bool(line.raw_text) and line.exam_id is not None and (
            normalize(line.raw_text) != normalize(line.exam.name)
        )
        line.needs_confirmation = (
            not line.selected and line.exam_id is not None
            and line.confidence < settings.MATCH_PRESELECT_THRESHOLD
        )
    # Lines the reader wasn't sure about go first. Sorted by the reading, not by what the patient ticked, so the
    # list doesn't reshuffle while they review it.
    for line in lines:
        line.doubtful = (line.exam_id is None and bool(line.raw_text)) or (
            line.exam_id is not None and line.raw_text and line.confidence < settings.MATCH_PRESELECT_THRESHOLD)
    lines.sort(key=lambda line: not line.doubtful)
    with_exam = [line for line in lines if line.exam_id]
    selected = [line.exam for line in with_exam if line.selected]
    # Every exam shows its price next to its name, also the ones left out, so toggling shows what it costs. Before
    # the rate is chosen it's the lowest one, as "Desde".
    prices = services.display_prices(order.lab, order.coverage, [line.exam for line in with_exam])
    for line in with_exam:
        line.price_clp, line.price_from = prices.get(line.exam_id, (None, False))
    return {
        "order": order,
        "lines": lines,
        "service_menu": _service_menu(order, lines) if order.is_service_booking else None,
        "to_review": sum(1 for line in lines if line.needs_confirmation or (line.exam_id is None and line.raw_text)),
        "exam_count": len(with_exam),
        "selected_count": len(selected),
        "quote": services.build_quote(selected, order.coverage, order.visit_fee_clp,
                                       order.visit_discount_clp) if order.coverage else None,
    }


def start(request):
    lab = _lab(request)
    if lab.show_landing and request.method == "GET":
        return landing(request, lab)
    return booking_start(request)


def landing(request, lab):
    """The business page: what it offers and at what price, with a Reservar button on every service."""
    coverages = list(Coverage.objects.filter(lab=lab, active=True).order_by("position", "id"))
    prices = {(p.exam_id, p.coverage_id): p.amount_clp for p in Price.objects.filter(exam__lab=lab, exam__active=True)}
    groups = {}
    for exam in Exam.objects.filter(lab=lab, active=True).order_by("id"):
        amounts = [prices.get((exam.pk, c.pk)) for c in coverages]
        if not any(a is not None for a in amounts):
            continue
        flat = len({a for a in amounts if a is not None}) == 1
        groups.setdefault(exam.category or "Servicios", []).append(
            {"exam": exam, "amounts": amounts, "flat": flat, "from": min(a for a in amounts if a is not None),
             "sizes": [(c, a) for c, a in zip(coverages, amounts) if a is not None]})
    for items in groups.values():
        items.sort(key=lambda item: (item["from"], item["exam"].name))
    by_size = {name: items for name, items in groups.items() if any(not i["flat"] for i in items)}
    return render(request, "orders/landing.html", {
        "lab": lab, "coverages": coverages, "groups": groups, "by_size": by_size,
        "hours": _hours_summary(lab),
    })


def _hours_summary(lab):
    days = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
    by_hours = {}
    for block in lab.opening_hours.order_by("weekday", "opens"):
        by_hours.setdefault((block.opens, block.closes), []).append(block.weekday)
    lines = []
    for (opens, closes), weekdays in sorted(by_hours.items(), key=lambda item: item[1][0]):
        name = (f"{days[weekdays[0]]} a {days[weekdays[-1]].lower()}"
                if len(weekdays) > 1 and weekdays == list(range(weekdays[0], weekdays[-1] + 1))
                else ", ".join(days[d] for d in weekdays))
        all_day = f"{opens:%H:%M}" == "00:00" and f"{closes:%H:%M}" == "23:59"
        lines.append(f"{name}: las 24 horas" if all_day else f"{name}: {opens:%H:%M} a {closes:%H:%M}")
    return lines


def booking_start(request):
    lab = _lab(request)
    form = OrderUploadForm(request.POST or None, request.FILES or None)
    wants_json = "application/json" in request.headers.get("Accept", "")
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        order = Order.objects.create(lab=lab, file=upload, content_type=upload.content_type)
        logger.info("Order %s: uploaded %r (%s, %d KB) for lab %s", order.public_id, upload.name,
                    upload.content_type, upload.size // 1024, lab.slug)
        jobs.enqueue(services.process_order, order.pk)
        if wants_json:
            return JsonResponse({"url": reverse("order", args=[order.public_id])})
        return redirect("order", public_id=order.public_id)
    if request.method == "POST":
        logger.info("Upload rejected: %s", form.errors.as_text().replace("\n", " "))
        if wants_json:
            return JsonResponse({"error": form.errors["file"][0]}, status=400)
    return render(request, "orders/start.html", {"form": form, "retention_days": settings.RETENTION_DAYS,
                                                "file_days_after_visit": settings.FILE_DAYS_AFTER_VISIT})


@require_POST
def start_upload(request):
    """Creates the order before its file, so the patient moves on to step 2 while the browser uploads it."""
    order = Order.objects.create(lab=_lab(request))
    logger.info("Order %s: created, file on its way", order.public_id)
    return JsonResponse({"id": str(order.public_id), "url": reverse("order", args=[order.public_id]),
                         "upload": reverse("upload_file", args=[order.public_id])})


@require_POST
def upload_file(request, public_id):
    order = _order(request, public_id)
    if order.file:
        return JsonResponse({"ok": True})
    if not order.awaiting_file:
        return JsonResponse({"error": "La orden ya no espera un archivo."}, status=409)
    form = OrderUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        logger.info("Order %s: late upload rejected: %s", order.public_id, form.errors.as_text().replace("\n", " "))
        order.status, order.error = Order.Status.FAILED, "upload_rejected"
        order.save(update_fields=["status", "error"])
        return JsonResponse({"error": form.errors["file"][0]}, status=400)
    upload = form.cleaned_data["file"]
    order.file, order.content_type = upload, upload.content_type
    order.save(update_fields=["file", "content_type"])
    logger.info("Order %s: file arrived %r (%s, %d KB)", order.public_id, upload.name, upload.content_type,
                upload.size // 1024)
    jobs.enqueue(services.process_order, order.pk)
    return JsonResponse({"ok": True})


UPLOAD_GRACE = timedelta(minutes=3)


def _expire_upload(order):
    """An order whose file never arrived (tab closed mid-upload) falls back to picking exams by hand."""
    if order.awaiting_file and order.created_at < timezone.now() - UPLOAD_GRACE:
        order.status, order.error = Order.Status.FAILED, "upload_lost"
        order.save(update_fields=["status", "error"])
        logger.info("Order %s: file never arrived", order.public_id)


@require_POST
def start_manual(request):
    lab = _lab(request)
    order = Order.objects.create(lab=lab, status=Order.Status.READY)
    service = Exam.objects.filter(lab=lab, active=True, pk=request.POST.get("service") or 0).first()
    if service is not None:
        services.add_exam(order, service)
    logger.info("Order %s: started without a file%s", order.public_id, f", with {service.name}" if service else "")
    return redirect("order", public_id=order.public_id)


def order_detail(request, public_id):
    """Step 2: coverage and address, filled in while the order is being read."""
    order = _order(request, public_id)
    _expire_upload(order)
    context = {"order": order, "details_form": OrderDetailsForm(instance=order, lab=order.lab)}
    if order.is_manual and not order.is_service_booking:
        context.update(_lines_context(order))
    context.update(_maps_context(order))
    return render(request, "orders/details.html", context)


def _maps_context(order):
    lab = order.lab
    return {
        "maps_key": settings.GOOGLE_MAPS_API_KEY,
        "maps_map_id": settings.GOOGLE_MAPS_MAP_ID,
        "lab_lat": lab.latitude,
        "lab_lng": lab.longitude,
    }


@require_POST
def order_details(request, public_id):
    order = _order(request, public_id)
    partial = request.headers.get("HX-Request") == "true"
    form = OrderDetailsForm(request.POST, instance=order, lab=order.lab, require_all=not partial)
    if form.is_valid():
        form.save()
        logger.info("Order %s: details set (coverage %s, address %s, %s km, visit $%s)", order.public_id,
                    order.coverage, "set" if order.address else "missing", order.distance_km, order.visit_fee_clp)
        if partial:
            context = {"order": order}
            if order.is_manual and not order.is_service_booking and "coverage" in form.changed_data:
                context.update(_lines_context(order), lines_oob=True)
            return render(request, "orders/partials/details_saved.html", context)
        return redirect("exams", public_id=order.public_id)
    if partial:
        return render(request, "orders/partials/details_saved.html", {"order": order, "form": form})
    context = {"order": order, "details_form": form}
    if order.is_manual and not order.is_service_booking:
        context.update(_lines_context(order))
    context.update(_maps_context(order))
    return render(request, "orders/details.html", context)


def exams(request, public_id):
    """Step 3: the exams read from the order and the final price."""
    order = _order(request, public_id)
    _expire_upload(order)
    if not order.has_details:
        messages.info(request, _details_missing(order.lab))
        return redirect("order", public_id=order.public_id)
    return render(request, "orders/exams.html", _lines_context(order))


@require_POST
def retry_order(request, public_id):
    order = _order(request, public_id)
    if order.file and order.status == Order.Status.FAILED:
        order.status = Order.Status.PENDING
        order.error = ""
        order.save(update_fields=["status", "error"])
        logger.info("Order %s: patient retried reading", order.public_id)
        jobs.enqueue(services.process_order, order.pk)
    return redirect("order", public_id=order.public_id)


@require_GET
def order_status(request, public_id):
    order = _order(request, public_id)
    _expire_upload(order)
    if order.is_reading:
        return HttpResponse(status=204)
    response = render(request, "orders/partials/reading_status.html", {"order": order})
    if order.details_prefilled or order.is_manual:
        response["HX-Refresh"] = "true"
    return response


@require_POST
def toggle_line(request, public_id, line_id):
    order = _order(request, public_id)
    line = get_object_or_404(order.lines, pk=line_id, exam__isnull=False)
    line.selected = not line.selected
    line.save(update_fields=["selected"])
    logger.info("Order %s: patient %s %s", order.public_id, "selected" if line.selected else "removed", line.exam.name)
    return render(request, "orders/partials/lines.html", _lines_context(order))


@require_POST
def choose_line(request, public_id, line_id, exam_id):
    order = _order(request, public_id)
    line = get_object_or_404(order.lines, pk=line_id)
    exam = get_object_or_404(Exam, pk=exam_id, lab=order.lab, active=True)
    services.choose_candidate(line, exam)
    logger.info("Order %s: patient chose %s for %r", order.public_id, exam.name, line.raw_text)
    return render(request, "orders/partials/lines.html", _lines_context(order))


@require_GET
def search_exams(request, public_id):
    order = _order(request, public_id)
    q = request.GET.get("q", "").strip()
    suggestions = []
    if q:
        suggestions = suggest_exams(Exam.objects.filter(lab=order.lab, active=True), q)
        selected_ids = set(order.lines.filter(selected=True).values_list("exam_id", flat=True))
        prices = services.display_prices(order.lab, order.coverage, [s.exam for s in suggestions])
        for suggestion in suggestions:
            suggestion.selected = suggestion.exam.id in selected_ids
            suggestion.price_clp, suggestion.price_from = prices.get(suggestion.exam.id, (None, False))
    return render(request, "orders/partials/search_results.html", {"order": order, "suggestions": suggestions, "q": q})


@require_POST
def add_exam(request, public_id, exam_id):
    order = _order(request, public_id)
    exam = get_object_or_404(Exam, pk=exam_id, lab=order.lab, active=True)
    services.add_exam(order, exam)
    logger.info("Order %s: patient added %s", order.public_id, exam.name)
    context = _lines_context(order)
    context["clear_search"] = True
    return render(request, "orders/partials/lines.html", context)


def _details_missing(lab):
    if lab.home_visits:
        if lab.business == "lab":
            return "Cuéntanos cómo vas a pagar y dónde te tomamos la muestra."
        return "Completa tus datos y la dirección para continuar."
    return "Completa tus datos para continuar."


def _needs_patient(order):
    return not order.patient_name or (order.lab.vocab.ask_rut and not order.patient_rut_valid)


def _booking_asks(order):
    return {"lab": order.lab, "ask_phone": not order.contact_phone, "ask_patient": _needs_patient(order),
            "ask_name": not (order.is_service_booking and order.patient_name)}


def _booking_form(order):
    initial = {"patient_name": order.patient_name, "patient_rut": order.patient_rut}
    return BookingForm(initial=initial, **_booking_asks(order))


def _quote_context(order, exams, booking_form=None, log_offers=True):
    prep = services.merge_prep(exams)
    days = slots.available_slots(order.lab, exclude_order=order, order=order)
    if not order.is_booked and log_offers:
        planner.log_offers(order, [offer for day in days for offer in day.offers], Order.Channel.WEB)
    quote = services.build_quote(exams, order.coverage, order.visit_fee_clp, order.visit_discount_clp)
    return {
        "fasting_from": slots.fasting_start(order.slot_start, prep.fasting_hours) if order.slot_start else "",
        "order": order,
        "coverage": order.coverage,
        "quote": quote,
        "prep": prep,
        "days": days,
        "has_deals": any(day.best_discount for day in days),
        "slot_label": slots.order_slot_label(order),
        "booking_form": booking_form or _booking_form(order),
        "progress": visit_progress(order),
        "deposit_clp": order.lab.deposit_for(quote.total_clp),
        "balance_clp": max(quote.total_clp - (order.paid_clp or 0), 0),
    }


def _quote_ready(request, order):
    if not order.has_details:
        messages.info(request, _details_missing(order.lab))
        return None
    exams = list(order.selected_exams())
    if not exams:
        messages.info(request, f"Marca al menos un {order.lab.vocab.item} para continuar.")
        return None
    return exams


def _not_ready_redirect(order):
    target = "exams" if order.has_details else "order"
    return redirect(target, public_id=order.public_id)


@require_GET
def schedule(request, public_id):
    """Step 4: pick the visit hour."""
    order = _order(request, public_id)
    exams = _quote_ready(request, order)
    if exams is None:
        return _not_ready_redirect(order)
    prefetch = "prefetch" in request.headers.get("Sec-Purpose", "") + request.headers.get("Purpose", "")
    if not prefetch and order.schedule_seen_at is None:
        Order.objects.filter(pk=order.pk, schedule_seen_at__isnull=True).update(schedule_seen_at=timezone.now())
    context = _quote_context(order, exams, log_offers=not prefetch)
    logger.info("Order %s: quote with %s for %d exams, total $%s", order.public_id, order.coverage, len(exams),
                context["quote"].total_clp)
    return render(request, "orders/schedule.html", context)


@require_POST
def book(request, public_id):
    order = _order(request, public_id)
    exams = _quote_ready(request, order)
    if exams is None:
        return _not_ready_redirect(order)
    form = BookingForm(request.POST, **_booking_asks(order))
    if form.is_valid():
        start = slots.parse_slot(form.cleaned_data["slot"])
        if form.ask_phone:
            order.contact_phone = form.cleaned_data["contact_phone"]
            order.save(update_fields=["contact_phone"])
        if form.ask_patient:
            order.patient_name = form.cleaned_data.get("patient_name", order.patient_name)
            if "patient_rut" in form.cleaned_data:
                order.patient_rut, order.patient_rut_valid = form.cleaned_data["patient_rut"], True
            order.save(update_fields=["patient_name", "patient_rut", "patient_rut_valid"])
            logger.info("Order %s: patient typed name and RUT", order.public_id)
        if start and slots.book(order, start):
            logger.info("Order %s: booked %s", order.public_id, start.isoformat())
            if order.channel == Order.Channel.WEB:
                jobs.enqueue(send_booking_confirmation, order.pk)
            return redirect(reverse("schedule", args=[order.public_id]) + "#booking")
        form.add_error("slot", "Esa hora ya no está disponible. Elige otra.")
    return render(request, "orders/schedule.html", _quote_context(order, exams, form), status=422)


@require_GET
def resume(request, public_id):
    """Link in the WhatsApp nudge: back to the furthest step the order can be on."""
    order = _order(request, public_id)
    if order.is_booked or (order.has_details and order.lines.filter(selected=True).exists()):
        return redirect("schedule", public_id=order.public_id)
    if order.has_details:
        return redirect("exams", public_id=order.public_id)
    return redirect("order", public_id=order.public_id)


@require_GET
def order_file(request, public_id):
    """The order's photo or PDF, for the patient to compare with the exams list (signed, short-lived URL)."""
    order = _order(request, public_id)
    if not order.file:
        raise Http404
    response = redirect(order.file.url)
    response["Cache-Control"] = "private, no-store"
    return response


def visit_progress(order, now=None):
    """What the patient sees about the visit itself on its day: scheduled, on the way, arrived or done."""
    if not order.is_booked or order.visit_status == Order.Visit.CANCELLED or not order.lab.home_visits:
        return None
    now = now or timezone.now()
    if order.completed_at:
        return {"state": "done"}
    if order.arrived_at:
        return {"state": "arrived"}
    if order.en_route_at:
        eta = timezone.localtime(order.eta_at) if order.eta_at and order.eta_at > now else None
        return {"state": "en_route", "eta": eta}
    if timezone.localdate(order.slot_start) == timezone.localdate(now):
        return {"state": "today"}
    return None


@require_GET
def visit_status(request, public_id):
    order = _order(request, public_id)
    return render(request, "orders/partials/visit_progress.html",
                  {"order": order, "progress": visit_progress(order), "slot_label": slots.order_slot_label(order)})


@require_POST
def pay(request, public_id):
    """Demo payment: records the chosen method and amount without charging anything."""
    order = _order(request, public_id)
    if not (order.lab.takes_payments and order.is_booked):
        raise Http404
    method = request.POST.get("method")
    if order.paid_at is None and method in Order.PaymentMethod.values:
        quote = services.build_quote(list(order.selected_exams()), order.coverage, order.visit_fee_clp,
                                     order.visit_discount_clp)
        deposit = order.lab.deposit_for(quote.total_clp)
        as_deposit = request.POST.get("amount") == "deposit" and 0 < deposit < quote.total_clp
        order.paid_at, order.payment_method = timezone.now(), method
        order.paid_clp, order.paid_deposit = (deposit, True) if as_deposit else (quote.total_clp, False)
        order.save(update_fields=["paid_at", "payment_method", "paid_clp", "paid_deposit"])
        logger.info("Order %s: demo %s with %s", order.public_id, "deposit" if as_deposit else "payment", method)
    return redirect(reverse("schedule", args=[order.public_id]) + "#payment")


@require_POST
def confirm_attendance(request, public_id):
    order = _order(request, public_id)
    if order.can_confirm:
        order.confirm_attendance()
        logger.info("Order %s: patient confirmed attendance on the web", order.public_id)
    return redirect(reverse("schedule", args=[order.public_id]) + "#booking")


@require_GET
def calendar_event(request, public_id):
    order = _order(request, public_id)
    if not order.is_booked:
        raise Http404
    ics = visit_ics(order, services.merge_prep(list(order.selected_exams())))
    response = HttpResponse(ics, content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="reserva.ics"'
    return response
