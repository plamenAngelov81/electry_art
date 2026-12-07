from decimal import Decimal

from django.conf import settings
from django.urls import reverse
from django.utils import translation

from .models import OrderEmailOutbox


def enqueue_order_confirmation(order):
    """
    Create a durable order confirmation email task.

    Must be called inside the payment settlement transaction.
    """

    if not order.is_paid:
        raise ValueError(
            "Cannot enqueue confirmation for an unpaid order."
        )

    if order.stripe_expected_amount is None:
        raise ValueError(
            "Cannot enqueue confirmation without payment amount."
        )

    paid_amount = (
        Decimal(order.stripe_expected_amount) / Decimal("100")
    )

    if order.language == "bg":
        subject, message = _bulgarian_confirmation(order, paid_amount)
    else:
        subject, message = _english_confirmation(order, paid_amount)

    outbox, created = OrderEmailOutbox.objects.get_or_create(
        order=order,
        defaults={
            "recipient": order.user_email or "",
            "subject": subject,
            "message": message,
        },
    )

    return outbox, created


def _english_confirmation(order, paid_amount):
    subject = (
        f"ElectryArt - Order confirmation "
        f"{order.order_serial_number}"
    )

    message = f"""\
Hello, {order.full_name},

Your order has been received successfully!

Order number: {order.order_serial_number}
Date: {order.created_at.strftime('%d.%m.%Y %H:%M')}
Total amount: {paid_amount:.2f} EUR
"""

    if order.user_id is not None:
        with translation.override(order.language):
            order_path = reverse("order_detail", kwargs={"pk": order.pk})

        order_url = f"{settings.SITE_BASE_URL}{order_path}"

        message += f"""

[ View order ]
{order_url}

If the link does not open, copy and paste the address into your browser:
{order_url}
"""

    message += """
Thank you for choosing ElectryArt!
"""

    return subject, message


def _bulgarian_confirmation(order, paid_amount):
    subject = f"ElectryArt - Потвърждение на поръчка {order.order_serial_number}"
    message = f"""\
Здравейте, {order.full_name},

Вашата поръчка беше получена успешно!

Номер на поръчката: {order.order_serial_number}
Дата: {order.created_at.strftime('%d.%m.%Y %H:%M')}
Обща сума: {paid_amount:.2f} EUR
"""
    if order.user_id is not None:
        with translation.override(order.language):
            order_path = reverse("order_detail", kwargs={"pk": order.pk})
        order_url = f"{settings.SITE_BASE_URL}{order_path}"
        message += f"""

[ Преглед на поръчката ]
{order_url}

Ако връзката не се отваря, копирайте и поставете адреса в браузъра си:
{order_url}
"""
    message += """
Благодарим Ви, че избрахте ElectryArt!
"""

    return subject, message
