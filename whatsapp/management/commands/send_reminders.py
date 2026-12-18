from django.core.management.base import BaseCommand

from orders import notify
from whatsapp import reviews, visit_reminders
from whatsapp.reminders import due, send_reminders


class Command(BaseCommand):
    help = "Sends the inactivity reminders and the visit reminders that are due."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, dry_run=False, **options):
        if dry_run:
            self.stdout.write(f"{len(list(due()))} inactivity, {len(list(visit_reminders.due()))} visit reminders, "
                              f"{len(list(notify.nudges_due()))} nudges, {len(list(reviews.due()))} review requests due")
            return
        self.stdout.write(f"{send_reminders()} inactivity, {visit_reminders.send_visit_reminders()} visit reminders, "
                          f"{notify.send_nudges()} nudges, {reviews.send_review_requests()} review requests sent")
