import logging
import time
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction

from catalog import fonasa
from catalog.models import Coverage, Exam, Price
from labs.geo import visit_fee

from .matching import MATCHER_VERSION, CatalogIndex, split_entry
from .models import Order, OrderLine
from .reader import get_reader
from .rut import format_rut

logger = logging.getLogger(__name__)


def process_order(order_id):
    order = Order.objects.select_related("lab").get(pk=order_id)
    order.status = Order.Status.READING
    order.save(update_fields=["status"])
    reader = get_reader()
    if reader.name == "fake":
        logger.warning("Order %s: READER_PROVIDER=fake, returning a fixed sample list without reading the file", order.public_id)
    started = time.monotonic()
    try:
        with order.file.open("rb") as fh:
            data = fh.read()
        logger.info("Order %s: reading %s (%d KB) with %s", order.public_id, order.content_type, len(data) // 1024,
                    getattr(reader, "model", reader.name))
        result = reader.read(data, order.content_type or "image/jpeg")
    except Exception as exc:
        logger.exception("Order %s: reading failed after %.1fs", order.public_id, time.monotonic() - started)
        order.status = Order.Status.FAILED
        order.error = str(exc)[:2000]
        order.save(update_fields=["status", "error"])
        return

    logger.info("Order %s: read %d entries in %.1fs (medical order: %s)", order.public_id, len(result.entries),
                time.monotonic() - started, result.is_medical_order)
    index = CatalogIndex(Exam.objects.filter(lab=order.lab, active=True))
    with transaction.atomic():
        order.lines.filter(origin=OrderLine.Origin.INFERRED).delete()
        position = 0
        for entry in result.entries:
            for part in split_entry(entry.text) or [entry.text]:
                line = OrderLine(order=order, position=position, raw_text=part[:300], legible=entry.legible)
                if entry.legible:
                    _apply_match(line, index.match(part, settings.MATCH_SUGGEST_THRESHOLD))
                line.save()
                _log_line(order, line)
                position += 1
        order.patient_name = result.patient_name.strip()[:160]
        order.patient_rut = format_rut(result.patient_rut) or result.patient_rut.strip()[:20]
        order.patient_rut_valid = bool(format_rut(result.patient_rut))
        order.doctor_name = result.doctor_name.strip()[:160]
        order.doctor_rut = format_rut(result.doctor_rut) or result.doctor_rut.strip()[:20]
        order.order_date = result.order_date.strip()[:40]
        order.extraction = result.raw
        order.reader_provider = result.provider
        order.reader_model = result.model
        order.prompt_version = result.prompt_version
        order.status = Order.Status.READY
        order.error = "" if result.is_medical_order else "not_medical_order"
        order.save(update_fields=[
            "patient_name", "patient_rut", "patient_rut_valid", "doctor_name", "doctor_rut", "order_date",
            "extraction", "reader_provider", "reader_model", "prompt_version", "status", "error",
        ])
    logger.info(
        "Order %s: patient name %s, RUT %s, doctor %s, doctor RUT %s, date %s", order.public_id,
        "found" if order.patient_name else "missing",
        "valid" if order.patient_rut_valid else ("invalid" if order.patient_rut else "missing"),
        "found" if order.doctor_name else "missing",
        "found" if order.doctor_rut else "missing",
        "found" if order.order_date else "missing",
    )
    prefill_details(order)


ADDRESS_FIELDS = ["address", "address_place_id", "latitude", "longitude", "apartment", "address_notes", "distance_km"]


def _same_phone(a, b):
    a, b = ("".join(ch for ch in phone if ch.isdigit())[-9:] for phone in (a, b))
    return len(a) == 9 and a == b


def prefill_details(order):
    """Copies coverage and address from the patient's last booking at this lab into the fields still empty.
    The patient sees them filled in and can change them."""
    if not order.patient_rut_valid:
        return False
    previous = (Order.objects.filter(lab=order.lab, patient_rut=order.patient_rut, slot_start__isnull=False)
                .exclude(pk=order.pk).select_related("coverage").order_by("-booked_at", "-created_at").first())
    if previous is None:
        return False
    if order.channel == Order.Channel.WHATSAPP and not _same_phone(previous.contact_phone, order.contact_phone):
        return False
    with transaction.atomic():
        current = Order.objects.select_for_update().get(pk=order.pk)
        fields = []
        if current.coverage_id is None and previous.coverage and previous.coverage.active:
            current.coverage, current.isapre = previous.coverage, previous.isapre
            fields += ["coverage", "isapre"]
        if order.lab.home_visits and not current.address and previous.address:
            fee = visit_fee(order.lab, previous.distance_km)
            if fee is not None:
                for name in ADDRESS_FIELDS:
                    setattr(current, name, getattr(previous, name))
                current.visit_fee_clp = fee
                fields += ADDRESS_FIELDS + ["visit_fee_clp"]
        if not fields:
            return False
        current.details_prefilled = True
        current.save(update_fields=fields + ["details_prefilled"])
    logger.info("Order %s: prefilled %s from the patient's booking %s", order.public_id,
                "coverage and address" if "address" in fields and "coverage" in fields
                else ("address" if "address" in fields else "coverage"), previous.public_id)
    return True


def _log_line(order, line):
    if not line.legible:
        verdict = "illegible"
    elif line.exam_id is None:
        verdict = "no match"
    else:
        verdict = f"{line.exam.name} ({line.confidence:.2f}, {'preselected' if line.selected else 'ask patient'})"
    logger.info("Order %s:   %r -> %s", order.public_id, line.raw_text, verdict)


def _apply_match(line, result):
    line.exam_id = result.exam_id
    line.confidence = result.confidence
    line.candidates = result.candidates
    line.matcher_version = MATCHER_VERSION
    line.selected = result.exam_id is not None and result.confidence >= settings.MATCH_PRESELECT_THRESHOLD


def add_exam(order, exam):
    line = order.lines.filter(exam=exam).first()
    if line:
        line.selected = True
        line.save(update_fields=["selected"])
        return line
    position = (order.lines.order_by("-position").values_list("position", flat=True).first() or 0) + 1
    return OrderLine.objects.create(
        order=order, position=position, exam=exam, confidence=1.0,
        origin=OrderLine.Origin.ADDED, selected=True,
    )


def choose_candidate(line, exam):
    line.exam = exam
    line.selected = True
    line.save(update_fields=["exam", "selected"])


@dataclass
class QuoteLine:
    exam: Exam
    amount_clp: int | None


@dataclass
class Quote:
    lines: list[QuoteLine]
    exams_clp: int
    visit_fee_clp: int
    total_clp: int
    missing_prices: bool
    visit_discount_clp: int = 0
    fonasa_bonus_clp: int = 0


def build_quote(exams, coverage, visit_fee_clp=0, visit_discount_clp=0):
    prices = dict(Price.objects.filter(exam__in=exams, coverage=coverage).values_list("exam_id", "amount_clp"))
    is_fonasa = coverage is not None and coverage.kind == Coverage.Kind.FONASA
    from_price = is_fonasa and coverage.lab.fonasa_bonus_from_price
    level = coverage.lab.fonasa_level if is_fonasa and not from_price else None
    if from_price:
        private = dict(Price.objects.filter(exam__in=exams, coverage__kind=Coverage.Kind.PRIVATE,
                                            coverage__lab=coverage.lab).values_list("exam_id", "amount_clp"))
    lines, bonus_total = [], 0
    for exam in exams:
        amount = prices.get(exam.id)
        if from_price:
            base = amount if amount is not None else private.get(exam.id)
            bonus = fonasa.bonus(exam.fonasa_code)
            if base is not None and bonus is not None:
                covered = min(bonus, base)
                amount, bonus_total = base - covered, bonus_total + covered
            else:
                amount = base
        elif level:
            copay = fonasa.copay(exam.fonasa_code, level)
            amount = copay if copay is not None else amount
        lines.append(QuoteLine(exam, amount))
    exams_clp = sum(l.amount_clp for l in lines if l.amount_clp is not None)
    visit_fee = visit_fee_clp or 0
    discount = min(visit_discount_clp or 0, visit_fee)
    return Quote(
        lines=lines,
        exams_clp=exams_clp,
        visit_fee_clp=visit_fee,
        total_clp=exams_clp + visit_fee - discount,
        missing_prices=any(l.amount_clp is None for l in lines),
        visit_discount_clp=discount,
        fonasa_bonus_clp=bonus_total,
    )


def display_prices(lab, coverage, exams):
    """{exam_id: (amount, from_price)} to show while choosing: the chosen rate's price, the only rate's, or the
    lowest across rates ("Desde"). One quote per active rate, so the cost doesn't grow with the exams."""
    exams = list(exams)
    if not exams:
        return {}
    coverage = coverage or lab.single_coverage
    if coverage is not None:
        return {line.exam.id: (line.amount_clp, False) for line in build_quote(exams, coverage).lines}
    amounts = {}
    for rate in Coverage.objects.filter(lab=lab, active=True).select_related("lab"):
        for line in build_quote(exams, rate).lines:
            if line.amount_clp is not None:
                amounts.setdefault(line.exam.id, set()).add(line.amount_clp)
    return {exam.id: (min(amounts[exam.id]), len(amounts[exam.id]) > 1) if exam.id in amounts else (None, False)
            for exam in exams}


@dataclass
class Prep:
    fasting_hours: int
    instructions: list[str]


def merge_prep(exams):
    instructions = []
    for exam in exams:
        for text in exam.prep_text.splitlines():
            text = text.strip()
            if text and text not in instructions:
                instructions.append(text)
    return Prep(max((e.fasting_hours for e in exams), default=0), instructions)
