from datetime import timedelta, timezone as dt_timezone

from django.utils import timezone

from .slots import SLOT, booked_minutes


def _escape(text):
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def visit_ics(order, prep):
    """An iCalendar event for the visit, with an alarm when the fast starts."""
    start = order.slot_start.astimezone(dt_timezone.utc)
    minutes = booked_minutes(order)
    end = start + (timedelta(minutes=minutes) if minutes else SLOT)
    fmt = "%Y%m%dT%H%M%SZ"
    lab = order.lab
    title = f"{lab.vocab.service.capitalize()}{' a domicilio' if lab.home_visits else ''} · {lab.name}"
    place = order.address if lab.home_visits else lab.address_line
    lines_text = [f"{title}."] + ([f"Dirección: {place}"] if place else [])
    if prep.fasting_hours:
        lines_text.append(f"Ayuno de {prep.fasting_hours} horas. Puedes tomar agua.")
    lines_text += prep.instructions
    alarms = []
    if prep.fasting_hours:
        alarms.append((prep.fasting_hours * 60, f"Desde ahora no comas: ayuno de {prep.fasting_hours} horas"))
    alarms.append((60, (f"En una hora llegamos a tomar tu muestra ({lab.name})" if lab.business == "lab"
                        else f"En una hora llegamos ({lab.name})") if lab.home_visits
                   else f"En una hora es tu hora en {lab.name}"))
    body = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//labvisit//ES", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{order.public_id}@labvisit",
        f"DTSTAMP:{timezone.now().astimezone(dt_timezone.utc).strftime(fmt)}",
        f"DTSTART:{start.strftime(fmt)}",
        f"DTEND:{end.strftime(fmt)}",
        f"SUMMARY:{_escape(title)}",
        f"LOCATION:{_escape(place)}",
        f"DESCRIPTION:{_escape(chr(10).join(lines_text))}",
    ]
    for minutes, text in alarms:
        body += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_escape(text)}", f"TRIGGER:-PT{minutes}M", "END:VALARM"]
    body += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(body) + "\r\n"
