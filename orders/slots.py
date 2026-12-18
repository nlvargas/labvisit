from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from labs.holidays import HOLIDAYS
from labs.models import Lab

from routing import planner
from routing.service import estimate_minutes

from .models import Order

SLOT = timedelta(hours=1)
WEEKDAYS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
WEEKDAYS_LONG = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic"]
MONTHS_LONG = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
               "noviembre", "diciembre"]


@dataclass
class Day:
    date: object
    offers: list

    @property
    def label(self):
        return day_label(self.date)

    @property
    def slots(self):
        return [offer.start for offer in self.offers]

    @property
    def best_discount(self):
        return max((offer.discount_clp for offer in self.offers), default=0)


def day_label(day, today=None):
    today = today or timezone.localdate()
    if day == today:
        return f"Hoy {day.day} {MONTHS[day.month - 1]}"
    if day == today + timedelta(days=1):
        return f"Mañana {day.day} {MONTHS[day.month - 1]}"
    return f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}"


def day_phrase(day, today=None):
    """For running text: "mañana, miércoles 21 de octubre" or "el jueves 23 de octubre"."""
    today = today or timezone.localdate()
    long = f"{WEEKDAYS_LONG[day.weekday()]} {day.day} de {MONTHS_LONG[day.month - 1]}"
    if day == today:
        return f"hoy, {long}"
    if day == today + timedelta(days=1):
        return f"mañana, {long}"
    return f"el {long}"


def hour_label(start, minutes=None):
    start = timezone.localtime(start)
    return f"{start:%H:%M} a {start + (timedelta(minutes=minutes) if minutes else SLOT):%H:%M}"


def slot_label(start, minutes=None):
    """Home visits get an arrival window; at the center (minutes given) the booking's own start and end."""
    local = timezone.localtime(start)
    day = f"{WEEKDAYS_LONG[local.weekday()]} {local.day} de {MONTHS_LONG[local.month - 1]}"
    if minutes:
        return f"{day}, de {local:%H:%M} a {local + timedelta(minutes=minutes):%H:%M}"
    return f"{day}, entre {local:%H:%M} y {local + SLOT:%H:%M}"


def booked_minutes(order):
    """How long a center booking lasts; None for home visits, which show an arrival window."""
    if order.lab.home_visits:
        return None
    return order.service_minutes or estimate_minutes(order)


def order_slot_label(order):
    return slot_label(order.slot_start, booked_minutes(order)) if order.slot_start else ""


def _step(lab):
    return SLOT if lab.home_visits else timedelta(minutes=lab.slot_minutes or 60)


def closures(lab, first, last):
    """Days off and blocked windows between two dates: {day: None} closes the whole day, {day: [(start, end)]}
    closes parts of it."""
    closed = {}
    if not lab.open_on_holidays:
        for day in HOLIDAYS:
            if first <= day <= last:
                closed[day] = None
    for block in lab.blocks.filter(date__gte=first, date__lte=last):
        if block.whole_day or closed.get(block.date, []) is None:
            closed[block.date] = None
        else:
            closed.setdefault(block.date, []).append(block.window())
    return closed


def overlaps(windows, start, end):
    return any(a < end and start < b for a, b in windows or [])


def _candidates(lab, now, closed=None):
    step = _step(lab)
    hours = {}
    for block in lab.opening_hours.all():
        hours.setdefault(block.weekday, []).append(block)
    earliest = now + timedelta(hours=lab.min_notice_hours)
    today = timezone.localdate(now)
    if closed is None:
        closed = closures(lab, today, today + timedelta(days=lab.booking_days_ahead))
    for offset in range(lab.booking_days_ahead + 1):
        day = today + timedelta(days=offset)
        if day in closed and closed[day] is None:
            continue
        for block in hours.get(day.weekday(), []):
            start = timezone.make_aware(datetime.combine(day, block.opens))
            end = timezone.make_aware(datetime.combine(day, block.closes))
            while start + step <= end:
                if start >= earliest and not overlaps(closed.get(day), start, start + step):
                    yield start
                start += step


def _taken(lab, exclude_order=None):
    booked = Order.objects.filter(lab=lab, slot_start__isnull=False).exclude(visit_status=Order.Visit.CANCELLED)
    if exclude_order is not None:
        booked = booked.exclude(pk=exclude_order.pk)
    return {row["slot_start"]: row["n"] for row in booked.values("slot_start").annotate(n=Count("id"))}


def available_slots(lab, now=None, exclude_order=None, order=None, day=None):
    """Free one-hour slots grouped by day. With an order that has an address, the slots that fit in the nurses'
    routes, each with its route discount; otherwise each hour takes one visit per nurse working. With day, only
    that day is computed."""
    now = now or timezone.now()
    taken = _taken(lab, exclude_order)
    today = timezone.localdate(now)
    closed = closures(lab, today, today + timedelta(days=lab.booking_days_ahead))
    by_day = {}
    for start in _candidates(lab, now, closed):
        if day is None or timezone.localdate(start) == day:
            by_day.setdefault(timezone.localdate(start), []).append(start)
    days = []
    for slot_day, starts in by_day.items():
        if lab.home_visits:
            offers = planner.offers_for_day(lab, slot_day, starts, order=order, exclude_order=exclude_order,
                                            now=now, taken=taken)
        else:
            offers = _center_offers(lab, slot_day, starts, order, exclude_order, closed.get(slot_day))
        if offers:
            days.append(Day(slot_day, offers))
    return days


def _center_offers(lab, day, starts, order, exclude_order, blocked=None):
    """Clients come to the center: a booking takes its whole length, and at any minute there can be as many
    bookings as people working then."""
    shifts = [(start, end) for _, start, end in planner.shifts_for(lab, day)]
    if not shifts:
        return []
    minutes = estimate_minutes(order) if order is not None else lab.slot_minutes
    booked = []
    for other in planner.day_orders(lab, day, exclude=exclude_order or order):
        begin = planner.minutes_of(other.slot_start)
        booked.append((begin, begin + (other.service_minutes or estimate_minutes(other))))
    offers = []
    for start in starts:
        begin = planner.minutes_of(start)
        end = begin + minutes
        if not any(a <= begin and end <= b for a, b in shifts):
            continue
        if overlaps(blocked, start, start + timedelta(minutes=minutes)):
            continue
        moments = [begin] + [a for a, _ in booked if begin < a < end]
        if all(sum(a <= m < b for a, b in booked) < sum(a <= m < b for a, b in shifts) for m in moments):
            offers.append(planner.Offer(start, minutes=minutes))
    return offers


def find_offer(days, start):
    return next((offer for day in days for offer in day.offers if offer.start == start), None)


def fasting_start(start, hours):
    """When the patient has to stop eating, as a readable phrase."""
    if not hours:
        return ""
    stop = timezone.localtime(start) - timedelta(hours=hours)
    day = timezone.localdate(start)
    when = "el día anterior" if stop.date() < day else "ese día"
    if stop.date() < day - timedelta(days=1):
        when = f"el {WEEKDAYS_LONG[stop.weekday()]} {stop.day}"
    return f"{stop:%H:%M} {when}"


def parse_slot(value):
    try:
        start = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return start if timezone.is_aware(start) else timezone.make_aware(start)


def book(order, start, now=None):
    """Books the slot if it's still offered and stores the new route. Returns False when it isn't."""
    with transaction.atomic():
        lab = Lab.objects.select_for_update().get(pk=order.lab_id)
        order.service_minutes = estimate_minutes(order)
        offer = find_offer(available_slots(lab, now, exclude_order=order, order=order,
                                           day=timezone.localdate(start)), start)
        if offer is None:
            return False
        previous = order.slot_start
        order.slot_start = start
        order.booked_at = timezone.now()
        order.visit_status = Order.Visit.REQUESTED
        order.visit_discount_clp = offer.discount_clp
        order.visit_reminder_sent_at = None
        order.patient_confirmed_at = None
        order.save(update_fields=["slot_start", "booked_at", "visit_status", "visit_discount_clp", "service_minutes",
                                  "patient_confirmed_at",
                                  "visit_reminder_sent_at"])
        day = timezone.localdate(start)
        if not lab.home_visits:
            return True
        planner.replan(lab, day, planner.RoutePlan.Trigger.BOOKING, now=now)
        if previous and timezone.localdate(previous) != day:
            planner.replan(lab, timezone.localdate(previous), planner.RoutePlan.Trigger.BOOKING, now=now)
    return True
