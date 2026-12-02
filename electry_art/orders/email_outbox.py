from decimal import Decimal

from django.conf import settings
from django.urls import reverse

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
        order_path = reverse(
            "order_detail",
            kwargs={"pk": order.pk},
        )

        order_url = (
            f"{settings.SITE_PROTOCOL}://"
            f"{settings.SITE_DOMAIN}{order_path}"
        )

        message += f"""

[ View order ]
{order_url}

If the link does not open, copy and paste the address into your browser:
{order_url}
"""

    message += """
Thank you for choosing ElectryArt!
"""

    outbox, created = OrderEmailOutbox.objects.get_or_create(
        order=order,
        defaults={
            "recipient": order.user_email or "",
            "subject": subject,
            "message": message,
        },
    )

    return outbox, created