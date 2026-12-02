from uuid import uuid4
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from django.core.mail import send_mail
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from electry_art.orders.models import OrderEmailOutbox, OrderEmailStatus

import logging


logger = logging.getLogger("electryart.orders")

@transaction.atomic
def claim_next_email():
    """
    Atomically claim the next available email task.

    Locked tasks are skipped to allow concurrent workers.
    """

    now = timezone.now()

    task = (
        OrderEmailOutbox.objects
        .select_for_update(skip_locked=True)
        .filter(
            status__in=[
                OrderEmailStatus.PENDING,
                OrderEmailStatus.RETRY,
            ],
            next_attempt_at__lte=now,
            attempts__lt=settings.ORDER_EMAIL_MAX_ATTEMPTS,
        )
        .order_by("next_attempt_at", "pk")
        .first()
    )

    if task is None:
        return None

    task.status = OrderEmailStatus.PROCESSING
    task.processing_claim = uuid4().hex
    task.processing_started_at = now
    task.last_attempt_at = now
    task.next_attempt_at = None
    task.attempts += 1

    task.save(
        update_fields=[
            "status",
            "processing_claim",
            "processing_started_at",
            "last_attempt_at",
            "next_attempt_at",
            "attempts",
        ]
    )

    return task


def send_claimed_email(task):
    """
    Send the stored email outside the database transaction.

    Raise an exception if the email cannot be sent.
    """

    if task.status != OrderEmailStatus.PROCESSING:
        raise ValueError(
            "Email task must be in PROCESSING status."
        )

    if not task.processing_claim:
        raise ValueError(
            "Email task has no processing claim."
        )

    validate_email(task.recipient)

    sent_count = send_mail(
        subject=task.subject,
        message=task.message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[task.recipient],
        fail_silently=False,
    )

    if sent_count != 1:
        raise RuntimeError(
            "SMTP backend did not confirm email sending."
        )


def mark_email_sent(task):
    """
    Mark an email as sent only if the worker
    still owns the processing claim.
    """

    updated = OrderEmailOutbox.objects.filter(
        pk=task.pk,
        status=OrderEmailStatus.PROCESSING,
        processing_claim=task.processing_claim,
    ).update(
        status=OrderEmailStatus.SENT,
        sent_at=timezone.now(),
        next_attempt_at=None,
        processing_started_at=None,
        processing_claim="",
        last_error="",
    )

    return updated == 1


def mark_email_failed(task, error):
    """
    Schedule another attempt or mark the task
    as permanently failed.
    """

    now = timezone.now()

    max_attempts = settings.ORDER_EMAIL_MAX_ATTEMPTS
    retry_delays = settings.ORDER_EMAIL_RETRY_DELAYS

    if (
        isinstance(error, ValidationError)
        or task.attempts >= max_attempts
    ):
        status = OrderEmailStatus.FAILED
        next_attempt_at = None

    else:
        delay = retry_delays[task.attempts - 1]

        status = OrderEmailStatus.RETRY
        next_attempt_at = now + timedelta(
            seconds=delay
        )

    updated = OrderEmailOutbox.objects.filter(
        pk=task.pk,
        status=OrderEmailStatus.PROCESSING,
        processing_claim=task.processing_claim,
    ).update(
        status=status,
        next_attempt_at=next_attempt_at,
        processing_started_at=None,
        processing_claim="",
        sent_at=None,
        last_error=type(error).__name__,
    )

    return updated == 1


class EmailProcessingTimeoutError(Exception):
    """Email processing exceeded the recovery timeout."""


@transaction.atomic
def recover_stale_emails():
    """
    Recover email tasks abandoned by interrupted workers.

    Interrupted attempts count toward the retry limit.
    """

    cutoff = timezone.now() - timedelta(
        seconds=settings.ORDER_EMAIL_PROCESSING_TIMEOUT
    )

    tasks = (
        OrderEmailOutbox.objects
        .select_for_update(skip_locked=True)
        .filter(
            status=OrderEmailStatus.PROCESSING,
            processing_started_at__lte=cutoff,
        )
        .order_by("processing_started_at", "pk")
    )

    recovered = 0

    for task in tasks:
        error = EmailProcessingTimeoutError(
            "Email processing timeout exceeded."
        )

        if mark_email_failed(task, error):
            recovered += 1

    return recovered


def process_next_email():
    """
    Claim and process one email task.

    Return True if a task was processed,
    or False if no task was available.
    """

    task = claim_next_email()

    if task is None:
        return False

    logger.info(
        "ORDER_EMAIL_ATTEMPT task_id=%s order_id=%s attempt=%s",
        task.pk,
        task.order_id,
        task.attempts,
    )

    # Verify that the processing claim is still valid.
    claim_is_valid = OrderEmailOutbox.objects.filter(
        pk=task.pk,
        status=OrderEmailStatus.PROCESSING,
        processing_claim=task.processing_claim,
    ).exists()

    if not claim_is_valid:
        logger.warning(
            "ORDER_EMAIL_CLAIM_LOST task_id=%s",
            task.pk,
        )
        return True

    try:
        send_claimed_email(task)

    except Exception as error:
        updated = mark_email_failed(task, error)

        if updated:
            logger.error(
                "ORDER_EMAIL_ATTEMPT_FAILED "
                "task_id=%s order_id=%s attempt=%s error_type=%s",
                task.pk,
                task.order_id,
                task.attempts,
                type(error).__name__,
            )
        else:
            logger.warning(
                "ORDER_EMAIL_CLAIM_LOST task_id=%s",
                task.pk,
            )

    else:
        updated = mark_email_sent(task)

        if updated:
            logger.info(
                "ORDER_EMAIL_SENT task_id=%s order_id=%s attempt=%s",
                task.pk,
                task.order_id,
                task.attempts,
            )
        else:
            logger.warning(
                "ORDER_EMAIL_CLAIM_LOST_AFTER_SEND task_id=%s",
                task.pk,
            )

    return True