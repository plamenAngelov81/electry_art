"""Aggregates for order reports, using stored order-item prices in EUR."""

from decimal import Decimal

from django.db.models import DecimalField, F, Q, Sum

from .models import OrderItemStatus


def order_amounts(orders):
    """Split current order values by payment status, in one database query."""
    line_amount = F("items__price") * (F("items__quantity") - F("items__cancelled_quantity"))

    def amount_for(is_paid):
        return Sum(
            line_amount,
            filter=Q(items__status=OrderItemStatus.ACTIVE, is_paid=is_paid),
            default=Decimal("0.00"),
            output_field=DecimalField(max_digits=30, decimal_places=2),
        )

    return orders.aggregate(
        paid_order_amount=amount_for(True),
        unpaid_order_amount=amount_for(False),
    )
