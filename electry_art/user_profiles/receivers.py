
import logging

from django.dispatch import receiver
from django.core.mail import send_mail
from django.conf import settings
from django.urls import reverse
from django.utils import translation

from electry_art.user_profiles.signals import user_registered


logger = logging.getLogger("electryart.user_profiles")
error_logger = logging.getLogger("electryart.errors")


@receiver(user_registered)
def send_welcome_email(sender, user=None, language=None, **kwargs):
    """
    Send a non-critical welcome email after registration.
    Email delivery failures must not interrupt registration.
    """
    if user is None or not user.email:
        return

    try:
        language = language if language in ("bg", "en") else settings.LANGUAGE_CODE
        with translation.override(language):
            site_url = f"{settings.SITE_BASE_URL}{reverse('index')}"

        if language == "bg":
            subject = "Добре дошли в ElectryArt 🎉"

            message = f"""\
Здравейте, {user.first_name or user.username},

Добре дошли в ElectryArt!

Вашият акаунт беше създаден успешно.

Можете да разгледате продуктите и да направите поръчка тук:
{site_url}

Ако имате въпроси, просто отговорете на този имейл или пишете на нашия екип за поддръжка.

Приятно пазаруване!
Екипът на ElectryArt
"""
        else:
            subject = "Welcome to ElectryArt 🎉"
            message = f"""\
Hello, {user.first_name or user.username},

Welcome to ElectryArt!

Your account has been created successfully.

You can browse our products and place an order here:
{site_url}

If you have any questions, simply reply to this email or contact our support team.

Happy shopping!
The ElectryArt team
"""

        sent_count = send_mail(
            subject=subject,
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
            fail_silently=False,
        )

        if sent_count == 1:
            logger.info(
                "WELCOME_EMAIL_SENT user_id=%s",
                user.pk,
            )
        else:
            error_logger.error(
                "WELCOME_EMAIL_FAILED user_id=%s reason=no_message_sent",
                user.pk,
            )

    except Exception as exc:
        error_logger.error(
            "WELCOME_EMAIL_FAILED user_id=%s error_type=%s",
            user.pk,
            type(exc).__name__,
        )