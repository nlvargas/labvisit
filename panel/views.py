import logging
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from labs.holidays import HOLIDAYS
from labs.models import Nurse, ScheduleBlock
from orders import services, slots
from orders.models import Order
from routing import planner

from catalog.models import Exam, Price

from . import metrics as week_metrics
from . import prices as price_list
from .access import lab_staff_required

logger = logging.getLogger(__name__)

ACTIONS = {
    "confirm": (Order.Visit.CONFIRMED, "Visita confirmada."),
    "complete": (Order.Visit.COMPLETED, "Visita marcada como realizada."),
    "cancel": (Order.Visit.CANCELLED, "Visita cancelada. La hora quedó libre."),
    "reopen": (Order.Visit.REQUESTED, "Visita vuelta a por confirmar."),
}


def _with_totals(orders):
    for order in orders:
        exams = list(order.selected_exams())
        order.exam_names = [exam.name for exam in exams]
        order.total_clp = (services.build_quote(exams, order.coverage, order.visit_fee_clp, order.visit_discount_clp)
                           .total_clp if order.coverage else None)
    return orders


def _week(request, today):
    start = parse_date(request.GET.get("week", "")) or today
    start -= timedelta(days=start.weekday())
    return start, [start + timedelta(days=i) for i in range(7)]


def _week_nav(start, days, today):
    return {
        "week_label": f"{days[0].day} {slots.MONTHS[days[0].month - 1]} al {days[-1].day} {slots.MONTHS[days[-1].month - 1]}",
        "prev_week": (days[0] - timedelta(days=7)).isoformat(),
        "next_week": (days[0] + timedelta(days=7)).isoformat(),
        "this_week": start <= today <= days[-1],
    }


@lab_staff_required
def agenda(request):
    lab = request.lab
    today = timezone.localdate()
    start, days = _week(request, today)
    booked = _with_totals(list(
        Order.objects.filter(lab=lab, slot_start__date__gte=days[0], slot_start__date__lte=days[-1])
        .select_related("coverage").order_by("slot_start")
    ))
    by_day = {day: [] for day in days}
    for order in booked:
        by_day[timezone.localdate(order.slot_start)].append(order)
    quotes = Order.objects.filter(lab=lab, slot_start__isnull=True, coverage__isnull=False, visit_fee_clp__isnull=False,
                                  created_at__gte=timezone.now() - timedelta(days=14))
    if lab.home_visits:
        quotes = quotes.exclude(address="")
    unbooked = _with_totals(list(quotes.select_related("coverage")[:50]))
    return render(request, "panel/agenda.html", {
        "lab": lab,
        "days": [{"date": day, "label": slots.day_label(day, today), "orders": by_day[day], "is_today": day == today,
                  "has_visits": any(o.visit_status != Order.Visit.CANCELLED for o in by_day[day])}
                 for day in days],
        **_week_nav(start, days, today),
        "unbooked": unbooked,
        "pending_count": sum(1 for o in booked if o.visit_status == Order.Visit.REQUESTED),
    })


ROUTE_COLORS = ["#2a9db0", "#d9822b", "#7a5cc7", "#3c9a5f"]


def _minutes_home(lab, stop):
    if stop.kind == "lab" or not stop.order or stop.order.latitude is None or lab.latitude is None:
        return 0
    return planner.travel_minutes(lab, (stop.order.latitude, stop.order.longitude), (lab.latitude, lab.longitude))


def _map_context(lab, orders, route=False, paths=None):
    stops = [{"lat": o.latitude, "lng": o.longitude, "title": o.patient_name or o.address}
             for o in orders if o.latitude is not None]
    lab_point = {"lat": lab.latitude, "lng": lab.longitude} if lab.latitude is not None else None
    return {"maps_key": settings.GOOGLE_MAPS_API_KEY, "maps_map_id": settings.GOOGLE_MAPS_MAP_ID,
            "map_points": {"lab": lab_point, "stops": stops, "route": route, "paths": paths}}


def _route_path(lab, stops):
    if lab.latitude is None:
        return None
    home = {"lat": lab.latitude, "lng": lab.longitude}
    points = [home]
    for stop in stops:
        if stop.kind == "lab":
            points.append(home)
        elif stop.order and stop.order.latitude is not None:
            points.append({"lat": stop.order.latitude, "lng": stop.order.longitude})
    return points + [home]


def _order(request, public_id):
    return get_object_or_404(Order.objects.select_related("coverage", "lab"), public_id=public_id, lab=request.lab)


@lab_staff_required
def order_detail(request, public_id):
    order = _order(request, public_id)
    exams = list(order.selected_exams())
    phone = "".join(ch for ch in order.contact_phone if ch.isdigit())
    quote = (services.build_quote(exams, order.coverage, order.visit_fee_clp, order.visit_discount_clp)
             if order.coverage else None)
    return render(request, "panel/order.html", {
        "order": order,
        "quote": quote,
        "balance_clp": max((quote.total_clp if quote else 0) - (order.paid_clp or 0), 0),
        "prep": services.merge_prep(exams),
        "slot_label": slots.order_slot_label(order),
        "whatsapp_url": f"https://wa.me/{phone}" if phone else "",
        "maps_url": (f"https://www.google.com/maps/search/?api=1&query={order.latitude},{order.longitude}"
                     if order.latitude is not None else ""),
        "week": timezone.localdate(order.slot_start).isoformat() if order.slot_start else "",
        **_map_context(order.lab, [order]),
    })


@require_POST
@lab_staff_required
def order_action(request, public_id, action):
    order = _order(request, public_id)
    if action == "notes":
        order.staff_notes = request.POST.get("staff_notes", "")[:2000]
        order.save(update_fields=["staff_notes"])
        messages.success(request, "Notas guardadas.")
        return redirect("panel_order", public_id=order.public_id)
    if action not in ACTIONS or not order.is_booked:
        raise Http404
    status, message = ACTIONS[action]
    order.visit_status = status
    if status == Order.Visit.COMPLETED and order.completed_at is None:
        order.completed_at = timezone.now()
    order.save(update_fields=["visit_status", "completed_at"])
    if action in ("cancel", "reopen") and order.lab.home_visits:
        planner.replan(order.lab, timezone.localdate(order.slot_start), planner.RoutePlan.Trigger.PANEL)
    logger.info("Panel: %s set order %s to %s", request.user.pk, order.public_id, status)
    messages.success(request, message)
    return redirect("panel_order", public_id=order.public_id)


@lab_staff_required
def order_file(request, public_id):
    order = _order(request, public_id)
    if not order.file:
        raise Http404
    return FileResponse(order.file.open("rb"), content_type=order.content_type or None)


def _maps_directions(lab, stops):
    if lab.latitude is None:
        return ""
    home = f"{lab.latitude},{lab.longitude}"
    points = [home if s.kind == "lab" else f"{s.order.latitude},{s.order.longitude}"
              for s in stops if s.kind == "lab" or (s.order and s.order.latitude is not None)]
    if not points:
        return ""
    url = f"https://www.google.com/maps/dir/?api=1&origin={home}&destination={home}&travelmode=driving"
    return url + "&waypoints=" + "|".join(points[:9])


@lab_staff_required
def route(request, day):
    lab = request.lab
    day = parse_date(day)
    if day is None:
        raise Http404
    if request.method == "POST":
        planner.replan(lab, day, planner.RoutePlan.Trigger.MANUAL)
        messages.success(request, "Ruta recalculada.")
        return redirect("panel_route", day=day.isoformat())
    plan = planner.current_plan(lab, day) or planner.replan(lab, day, planner.RoutePlan.Trigger.MANUAL)
    stops = list(plan.stops.select_related("order", "nurse"))
    for stop in stops:
        stop.service_min = (stop.departure - stop.start).total_seconds() / 60 if stop.departure else None
    groups = []
    for stop in stops:
        if not groups or groups[-1]["nurse"] != stop.nurse:
            groups.append({"nurse": stop.nurse, "stops": [], "color": ROUTE_COLORS[len(groups) % len(ROUTE_COLORS)]})
        groups[-1]["stops"].append(stop)
    for group in groups:
        if group["nurse"]:
            group["nurse_url"] = (lab.absolute_url("nurse_route", group["nurse"].route_token())
                                  + f"?day={day.isoformat()}")
        timed = [s for s in group["stops"] if s.departure]
        group["back"] = (timed[-1].departure + timedelta(minutes=_minutes_home(lab, timed[-1]))) if timed else None
        group["maps_url"] = _maps_directions(lab, group["stops"])
    return render(request, "panel/route.html", {
        "lab": lab,
        "plan": plan,
        "stops": stops,
        "day_phrase": slots.day_phrase(day),
        "week": day.isoformat(),
        "late": [s for s in stops if s.late_min >= 1],
        "visit_count": sum(1 for s in stops if s.kind == "visit"),
        "groups": groups,
        "several": len(groups) > 1,
        "maps_url": _maps_directions(lab, stops) if len(groups) <= 1 else "",
        **_map_context(lab, [s.order for s in stops if s.order], route=plan.method not in ("no coordinates", "empty"),
                       paths=[{"color": g["color"], "points": _route_path(lab, g["stops"]),
                               "count": sum(1 for s in g["stops"] if s.kind == "visit")} for g in groups]),
    })


@lab_staff_required
def metrics(request):
    lab = request.lab
    today = timezone.localdate()
    start, days = _week(request, today)
    return render(request, "panel/metrics.html", {
        "lab": lab, "m": week_metrics.week_metrics(lab, days), **_week_nav(start, days, today),
    })


def _block_conflicts(block):
    """Bookings inside a block. They stay booked; the business decides whether to move them."""
    start, end = block.window()
    found = []
    for order in (Order.objects.filter(lab=block.lab, slot_start__date=block.date)
                  .exclude(visit_status=Order.Visit.CANCELLED).order_by("slot_start")):
        length = timedelta(minutes=slots.booked_minutes(order) or 60)
        if order.slot_start < end and start < order.slot_start + length:
            found.append(order)
    return found


def _parse_time(value):
    from datetime import time
    try:
        hour, minute = (int(part) for part in value.split(":")[:2])
        return time(hour, minute)
    except (ValueError, AttributeError):
        return None


@lab_staff_required
def blocks(request):
    lab = request.lab
    today = timezone.localdate()
    if request.method == "POST":
        day = parse_date(request.POST.get("date", ""))
        whole = request.POST.get("whole_day") == "on"
        starts, ends = _parse_time(request.POST.get("starts")), _parse_time(request.POST.get("ends"))
        if day is None or day < today:
            messages.error(request, "Elige una fecha de hoy en adelante.")
        elif not whole and (starts is None or ends is None or starts >= ends):
            messages.error(request, "Indica desde y hasta qué hora, o marca el día completo.")
        else:
            block = ScheduleBlock.objects.create(lab=lab, date=day, starts=None if whole else starts,
                                                 ends=None if whole else ends,
                                                 reason=request.POST.get("reason", "").strip()[:120])
            logger.info("Panel: %s blocked %s for lab %s", request.user.pk, block, lab.slug)
            conflicts = _block_conflicts(block)
            messages.success(request, "Bloqueo agregado. Ya no se ofrecen horas en ese horario.")
            if conflicts:
                names = ", ".join(f"{timezone.localtime(o.slot_start):%H:%M} {o.patient_name or 'sin nombre'}"
                                  for o in conflicts)
                messages.warning(request, f"Estas reservas quedan dentro del bloqueo y no se cancelaron: {names}. "
                                          f"Contáctalas para moverlas.")
        return redirect("panel_blocks")
    upcoming = [{"block": b, "conflicts": _block_conflicts(b)} for b in lab.blocks.filter(date__gte=today)]
    holidays = [(day, name) for day, name in sorted(HOLIDAYS.items()) if today <= day <= today + timedelta(days=90)]
    return render(request, "panel/blocks.html", {"lab": lab, "upcoming": upcoming, "holidays": holidays,
                                                 "today": today})


@require_POST
@lab_staff_required
def delete_block(request, block_id):
    block = get_object_or_404(ScheduleBlock, pk=block_id, lab=request.lab)
    block.delete()
    messages.success(request, "Bloqueo eliminado. Esas horas vuelven a ofrecerse.")
    return redirect("panel_blocks")


@lab_staff_required
def prices(request):
    lab = request.lab
    covs, table = price_list.rows(lab)
    if request.method == "POST":
        errors = _save_prices(request.POST, lab, covs, [exam for exam, _ in table])
        if not errors:
            messages.success(request, "Precios guardados.")
            return redirect("panel_prices")
        for error in errors:
            messages.error(request, error)
        covs, table = price_list.rows(lab)
    return render(request, "panel/prices.html", {"lab": lab, "coverages": covs, "table": table})


def _int_or_none(value, label, errors):
    value = (value or "").strip().replace(".", "").replace("$", "")
    if not value:
        return None
    if not value.isdigit():
        errors.append(f"{label}: '{value}' no es un número entero.")
        return None
    return int(value)


def _save_prices(data, lab, covs, exams):
    errors = []
    with transaction.atomic():
        targets = [(str(exam.pk), exam) for exam in exams]
        if data.get("name-new", "").strip():
            targets.append(("new", Exam(lab=lab, sample_type=Exam.SampleType.OTHER)))
        names = {exam.name.strip().lower() for exam in exams}
        for key, exam in targets:
            name = data.get(f"name-{key}", exam.name).strip()
            if not name:
                errors.append("Cada servicio necesita un nombre.")
                continue
            if key == "new" and name.lower() in names:
                errors.append(f"Ya existe un servicio llamado {name}.")
                continue
            exam.name = name[:160]
            exam.category = data.get(f"category-{key}", exam.category).strip()[:80]
            exam.duration_min = _int_or_none(data.get(f"duration-{key}"), name, errors)
            exam.active = data.get(f"active-{key}") == "on" if key != "new" else True
            exam.save()
            for cov in covs:
                amount = _int_or_none(data.get(f"price-{key}-{cov.pk}"), f"{name} ({cov.name})", errors)
                if amount is None:
                    Price.objects.filter(exam=exam, coverage=cov).delete()
                else:
                    Price.objects.update_or_create(exam=exam, coverage=cov, defaults={"amount_clp": amount})
        if errors:
            transaction.set_rollback(True)
    return errors


@lab_staff_required
def prices_export(request):
    content = price_list.export_workbook(request.lab)
    response = HttpResponse(content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    filename = f"precios-{request.lab.slug}-{timezone.localdate():%Y-%m-%d}.xlsx"
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@require_POST
@lab_staff_required
def prices_import(request):
    upload = request.FILES.get("file")
    if upload is None:
        messages.error(request, "Elige un archivo Excel.")
        return redirect("panel_prices")
    if upload.size > 5 * 1024 * 1024:
        messages.error(request, "El archivo pesa más de 5 MB.")
        return redirect("panel_prices")
    result = price_list.import_workbook(request.lab, upload.read())
    if result.created or result.updated:
        messages.success(request, f"Excel cargado: {result.updated} servicios actualizados y {result.created} nuevos.")
    for error in result.errors[:10]:
        messages.error(request, error)
    if len(result.errors) > 10:
        messages.error(request, f"Y {len(result.errors) - 10} filas más con errores.")
    if result.ignored_columns:
        messages.warning(request, "Columnas que no reconocimos y no se usaron: " + ", ".join(result.ignored_columns))
    logger.info("Lab %s: price list upload, %d updated, %d created, %d errors", request.lab.slug, result.updated,
                result.created, len(result.errors))
    return redirect("panel_prices")


def _patient_whatsapp(order, text):
    digits = "".join(ch for ch in order.contact_phone if ch.isdigit())
    if len(digits) == 9 and digits.startswith("9"):
        digits = "56" + digits
    return f"https://wa.me/{digits}?text={quote(text)}" if len(digits) >= 11 else ""


def _nurse(request, token):
    if not request.lab or not token:
        raise Http404
    return get_object_or_404(Nurse, lab=request.lab, access_token=token, is_active=True)


NURSE_ACTIONS = ("en-route", "arrived", "done")


def nurse_route(request, token):
    """A nurse's visits for the day, opened from a private link on her phone. No login."""
    nurse = _nurse(request, token)
    lab = nurse.lab
    today = timezone.localdate()
    day = parse_date(request.GET.get("day", "")) or today
    plan = planner.current_plan(lab, day) or planner.replan(lab, day, planner.RoutePlan.Trigger.MANUAL)
    stops = list(plan.stops.filter(nurse=nurse).select_related("order", "order__coverage"))
    for stop in stops:
        if stop.order:
            stop.exam_names = [e.name for e in stop.order.selected_exams()]
            stop.phone_digits = "".join(ch for ch in stop.order.contact_phone if ch.isdigit())
    return render(request, "panel/nurse.html", {
        "lab": lab, "nurse": nurse, "stops": stops, "day": day, "day_label": slots.day_label(day, today),
        "is_today": day == today, "token": token,
        "prev_day": (day - timedelta(days=1)).isoformat(), "next_day": (day + timedelta(days=1)).isoformat(),
        "maps_url": _maps_directions(lab, stops),
        "visit_count": sum(1 for s in stops if s.kind == "visit"),
    })


@require_POST
def nurse_action(request, token, public_id, action):
    nurse = _nurse(request, token)
    order = get_object_or_404(Order, lab=nurse.lab, public_id=public_id, slot_start__isnull=False)
    if action not in NURSE_ACTIONS:
        raise Http404
    now = timezone.now()
    day = timezone.localdate(order.slot_start)
    back = reverse("nurse_route", args=[token]) + f"?day={day.isoformat()}#visit-{order.public_id}"
    if action == "en-route":
        stop = order.route_stops.filter(plan=planner.current_plan(nurse.lab, day)).first()
        minutes = max(5, round(stop.travel_min / 5) * 5) if stop and stop.travel_min else None
        order.en_route_at = now
        order.eta_at = now + timedelta(minutes=minutes) if minutes else None
        order.save(update_fields=["en_route_at", "eta_at"])
        first_name = order.patient_name.split(" ")[0] if order.patient_name else ""
        text = (f"Hola{' ' + first_name if first_name else ''}, soy {nurse.name.split(' ')[0]}, de "
                f"{nurse.lab.name}. Voy en camino a tomar tu muestra"
                f"{f', llego en unos {minutes} minutos' if minutes else ''}.")
        url = _patient_whatsapp(order, text)
        logger.info("Nurse %s: on the way to order %s", nurse.pk, order.public_id)
        return redirect(url or back)
    if action == "arrived":
        order.arrived_at = now
        order.save(update_fields=["arrived_at"])
    else:
        order.completed_at = now
        order.arrived_at = order.arrived_at or now
        order.visit_status = Order.Visit.COMPLETED
        order.save(update_fields=["completed_at", "arrived_at", "visit_status"])
        if day == timezone.localdate(now):
            planner.replan(nurse.lab, day, planner.RoutePlan.Trigger.PANEL, now=now)
    logger.info("Nurse %s: %s order %s", nurse.pk, action, order.public_id)
    return redirect(back)
