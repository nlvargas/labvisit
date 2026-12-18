"""A while after a visit is done, a WhatsApp asking how it went. Happy patients get the Google review link;
the rest are asked what went wrong, and that stays in the panel."""
import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from orders.models import Order

from .client import get_client
from .visit_reminders import whatsapp_number

logger = logging.getLogger(__name__)

RATINGS = [5, 4, 3, 2, 1]
# visits done longer ago than this are not asked, so turning the survey on doesn't reach old patients
MAX_AGE = timedelta(days=2)


def due(now=None):
    if not settings.WHATSAPP_REVIEW_TEMPLATE:
        return Order.objects.none()
    now = now or timezone.now()
    start, end = settings.WHATSAPP_REVIEW_HOURS
    if not start <= timezone.localtime(now).hour < end:
        return Order.objects.none()
    ready = now - timedelta(hours=settings.WHATSAPP_REVIEW_DELAY_HOURS)
    return (Order.objects
            .filter(visit_status=Order.Visit.COMPLETED, completed_at__lte=ready, completed_at__gte=now - MAX_AGE,
                    review_requested_at__isnull=True, lab__ask_for_review=True)
            .exclude(lab__whatsapp_phone_number_id="")
            .exclude(contact_phone="")
            .select_related("lab"))


def send_review_requests(now=None, client=None):
    now = now or timezone.now()
    sent = 0
    for order in due(now):
        to = whatsapp_number(order.contact_phone)
        if not to:
            continue
        if not Order.objects.filter(pk=order.pk, review_requested_at__isnull=True).update(review_requested_at=now):
            continue
        try:
            (client or get_client(order.lab)).send_template(
                to, settings.WHATSAPP_REVIEW_TEMPLATE, settings.WHATSAPP_VISIT_REMINDER_LANGUAGE,
                [order.lab.name, order.lab.vocab.service], [f"rate_{n}_{order.public_id}" for n in RATINGS])
        except Exception:
            logger.exception("Order %s: review request failed", order.public_id)
            Order.objects.filter(pk=order.pk).update(review_requested_at=None)
            continue
        logger.info("Order %s: review request sent", order.public_id)
        sent += 1
    return sent
