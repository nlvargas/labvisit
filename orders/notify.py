"""WhatsApp messages the web flow sends on its own: the booking confirmation and the nudge to finish a booking.
Both are approved templates, because the patient may never have written to the lab's number."""
import logging
from datetime import timedelta

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from .models import Order

logger = logging.getLogger(__name__)


def send_booking_confirmation(order_pk, client=None):
    """Right after a web booking: {{1}} lab, {{2}} day and hour, {{3}} preparation, {{4}} link to the booking."""
    from whatsapp.client import get_client
    from whatsapp.visit_reminders import parameters, whatsapp_number

    if not settings.WHATSAPP_BOOKED_TEMPLATE:
        return False
    order = Order.objects.select_related("lab").get(pk=order_pk)
    to = whatsapp_number(order.contact_phone)
    if not to or not order.slot_start or not order.lab.whatsapp_phone_number_id:
        return False
    try:
        (client or get_client(order.lab)).send_template(
            to, settings.WHATSAPP_BOOKED_TEMPLATE, settings.WHATSAPP_VISIT_REMINDER_LANGUAGE,
            parameters(order, timezone.localdate()))
    except Exception:
        logger.exception("Order %s: booking confirmation failed", order.public_id)
        return False
    logger.info("Order %s: booking confirmation sent", order.public_id)
    return True


def resume_url(order):
    return order.lab.public_url + reverse("resume", args=[order.public_id])


def nudges_due(now=None):
    """Web orders with a phone, left before booking, between NUDGE_AFTER and a day ago; one nudge each."""
    if not settings.WHATSAPP_NUDGE_TEMPLATE:
        return Order.objects.none()
    now = now or timezone.now()
    start, end = settings.WHATSAPP_REMINDER_HOURS
    if not start <= timezone.localtime(now).hour < end:
        return Order.objects.none()
    return (Order.objects
            .filter(channel=Order.Channel.WEB, slot_start__isnull=True, nudge_sent_at__isnull=True,
                    created_at__lte=now - timedelta(minutes=settings.WHATSAPP_NUDGE_AFTER_MINUTES),
                    created_at__gte=now - timedelta(hours=settings.WHATSAPP_REMINDER_WINDOW_HOURS))
            .exclude(contact_phone="")
            .exclude(lab__whatsapp_phone_number_id="")
            .select_related("lab"))


def send_nudges(now=None, client=None):
    """{{1}} lab, {{2}} link back to the step where the patient left."""
    from whatsapp.client import get_client
    from whatsapp.visit_reminders import whatsapp_number

    now = now or timezone.now()
    sent = 0
    for order in nudges_due(now):
        to = whatsapp_number(order.contact_phone)
        if not to:
            continue
        # someone who booked another order since then doesn't need it
        if Order.objects.filter(lab=order.lab, contact_phone=order.contact_phone, slot_start__isnull=False,
                                created_at__gte=order.created_at).exists():
            Order.objects.filter(pk=order.pk).update(nudge_sent_at=now)
            continue
        if not Order.objects.filter(pk=order.pk, nudge_sent_at__isnull=True).update(nudge_sent_at=now):
            continue
        try:
            (client or get_client(order.lab)).send_template(
                to, settings.WHATSAPP_NUDGE_TEMPLATE, settings.WHATSAPP_VISIT_REMINDER_LANGUAGE,
                [order.lab.name, resume_url(order)])
        except Exception:
            logger.exception("Order %s: nudge failed", order.public_id)
            Order.objects.filter(pk=order.pk).update(nudge_sent_at=None)
            continue
        logger.info("Order %s: nudge to finish the booking sent", order.public_id)
        sent += 1
    return sent
