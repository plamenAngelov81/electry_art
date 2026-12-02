from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from electry_art.orders.email_worker import (
    process_next_email,
    recover_stale_emails,
)


class Command(BaseCommand):
    help = "Process pending order confirmation emails."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=100,
            help="Maximum number of tasks to process per run.",
        )

    def handle(self, *args, **options):
        limit = options["limit"]

        if limit < 1:
            raise CommandError(
                "Limit must be a positive integer."
            )

        max_attempts = settings.ORDER_EMAIL_MAX_ATTEMPTS
        retry_delays = settings.ORDER_EMAIL_RETRY_DELAYS

        if (
            max_attempts < 1
            or len(retry_delays) != max_attempts - 1
            or any(delay <= 0 for delay in retry_delays)
            or settings.ORDER_EMAIL_PROCESSING_TIMEOUT <= 0
        ):
            raise CommandError(
                "Invalid order email worker configuration."
            )

        recovered = recover_stale_emails()

        self.stdout.write(
            f"Recovered stale tasks: {recovered}"
        )

        processed = 0

        while processed < limit:
            if not process_next_email():
                break

            processed += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Processed email tasks: {processed}"
            )
        )