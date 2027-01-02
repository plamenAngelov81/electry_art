from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from decimal import Decimal
from electry_art.products.models import Product
from electry_art.user_profiles.models import UserProfile
from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext_lazy


class OrderItemStatus(models.TextChoices):
    ACTIVE = "active", gettext_lazy("Active")
    CANCELLED = "cancelled", gettext_lazy("Cancelled")


class Order(models.Model):
    user = models.ForeignKey(
        UserProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='orders',
    )
    order_serial_number = models.CharField(
        max_length=100, unique=True
    )

    full_name = models.CharField(
        max_length=100
    )
    address = models.TextField()

    phone = models.CharField(
        max_length=20
    )
    user_email = models.EmailField(
        max_length=254,
        null=True,
        blank=True
    )

    language = models.CharField(
        max_length=2,
        choices=[("bg", "Bulgarian"), ("en", "English")],
        default="en",
        editable=False,
    )

    created_at = models.DateTimeField(
        auto_now_add=True, db_index=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    is_accepted = models.BooleanField(
        default=False,
        db_index=True
    )

    is_sent = models.BooleanField(
        default=False,
        db_index=True
    )

    is_paid = models.BooleanField(
        default=False,
        db_index=True
    )

    paid_at = models.DateTimeField(
        null=True,
        blank=True
    )

    payment_provider = models.CharField(
        max_length=20,
        default="stripe"
    )

    stripe_checkout_session_id = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        db_index=True
    )

    stripe_payment_intent_id = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        db_index=True
    )

    stripe_expected_amount = models.PositiveBigIntegerField(
        null=True,
        blank=True,
    )

    # Stable anonymous browser-cart identity for webhook-independent reconciliation.
    guest_cart_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True
    )

    checkout_attempt_key = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
    )

    checkout_cart_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        default="",
    )

    stripe_checkout_url = models.URLField(
        max_length=2048,
        blank=True,
        default=""
    )

    checkout_processing_claim = models.CharField(
        max_length=32,
        blank=True,
        default=""
    )

    checkout_processing_started_at = models.DateTimeField(
        null=True,
        blank=True
    )

    stripe_expected_currency = models.CharField(
        max_length=3,
        default="eur",
    )


    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=Q(language__in=["bg", "en"]),
                name="order_valid_language",
            ),
        ]

    def __str__(self):
        return f"Order #{self.order_serial_number} by {self.full_name}"

    @property
    def total_price(self):
        return sum(
            (
                item.total_price
                for item in self.items.all()
                if item.status == OrderItemStatus.ACTIVE
            ),
            Decimal("0.00")
        )



class OrderItem(models.Model):
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='items'
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    product_name = models.CharField(
        max_length=300
    )

    quantity = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
    )

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )

    status = models.CharField(
        max_length=20,
        choices=OrderItemStatus.choices,
        default=OrderItemStatus.ACTIVE,
        db_index=True,
    )

    cancelled_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cancelled_order_items",
    )

    cancelled_quantity = models.PositiveIntegerField(
        default=0,
        validators=[MinValueValidator(0)],
    )

    cancel_reason = models.TextField(
        blank=True,
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(cancelled_quantity__lte=F("quantity")),
                name="orderitem_cancelled_quantity_lte_quantity",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gte=1),
                name="orderitem_quantity_gte_1",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=OrderItemStatus.ACTIVE, cancelled_quantity__lt=F("quantity"))
                    | Q(status=OrderItemStatus.CANCELLED, cancelled_quantity=F("quantity"))
                ),
                name="orderitem_status_matches_quantity",
            ),
        ]

    def __str__(self):
        name = self.product_name or (self.product.name if self.product else "Deleted product")
        return f"{name} x {self.quantity}"

    @property
    def active_quantity(self):
        return self.quantity - self.cancelled_quantity

    @property
    def is_cancelled(self):
        return self.cancelled_quantity >= self.quantity

    @property
    def is_partially_cancelled(self):
        return (
                0 < self.cancelled_quantity < self.quantity
        )

    @property
    def total_price(self):
        return self.price * self.active_quantity


class OrderEmailStatus(models.TextChoices):
    PENDING = "pending", gettext_lazy("Pending")
    PROCESSING = "processing", gettext_lazy("Processing")
    RETRY = "retry", gettext_lazy("Retry scheduled")
    SENT = "sent", gettext_lazy("Sent")
    FAILED = "failed", gettext_lazy("Failed")


class OrderEmailOutbox(models.Model):
    order = models.OneToOneField(
        Order,
        on_delete=models.PROTECT,
        related_name="email_confirmation",
    )

    recipient = models.EmailField(
        max_length=254,
    )

    subject = models.CharField(
        max_length=255,
    )

    message = models.TextField()

    status = models.CharField(
        max_length=20,
        choices=OrderEmailStatus.choices,
        default=OrderEmailStatus.PENDING,
    )

    attempts = models.PositiveIntegerField(
        default=0,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    last_attempt_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    next_attempt_at = models.DateTimeField(
        default=timezone.now,
        null=True,
        blank=True,
    )

    processing_started_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    processing_claim = models.CharField(
        max_length=32,
        blank=True,
        default="",
    )

    sent_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    last_error = models.TextField(
        blank=True,
        default="",
    )

    manually_sent_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
    )

    manually_sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        related_name="manually_sent_order_emails",
    )

    class Meta:
        ordering = ["created_at"]

        indexes = [
            models.Index(
                fields=["status", "next_attempt_at"],
                name="order_email_due_idx",
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=Q(
                    status__in=OrderEmailStatus.values
                ),
                name="order_email_valid_status",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=OrderEmailStatus.SENT,
                      sent_at__isnull=False)
                    | (
                        ~Q(status=OrderEmailStatus.SENT)
                        & Q(sent_at__isnull=True)
                    )
                ),
                name="order_email_sent_at_consistent",
            ),
            models.CheckConstraint(
                condition=(
                    Q(manually_sent_at__isnull=True, manually_sent_by__isnull=True)
                    | Q(
                        status=OrderEmailStatus.FAILED,
                        manually_sent_at__isnull=False,
                        manually_sent_by__isnull=False,
                    )
                ),
                name="order_email_manual_sent_consistent",
            ),
        ]

    def __str__(self):
        return (
            f"{self.order.order_serial_number} - "
            f"{self.get_status_display()}"
        )
