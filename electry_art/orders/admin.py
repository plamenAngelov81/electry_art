from django.contrib import admin

from electry_art.orders.models import Order, OrderEmailOutbox, OrderItem


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "order_serial_number",
        "full_name",
        "user",
        "is_paid",
        "is_accepted",
        "is_sent",
        "created_at",
        "total_price",
    )
    search_fields = (
        "order_serial_number",
        "full_name",
        "user__username",
        "user_email",
        "phone",
    )
    list_filter = ("is_paid", "is_sent", "is_accepted", "language", "created_at")
    ordering = ("-created_at", "-id")
    readonly_fields = (
        "created_at",
        "updated_at",
        "is_paid",
        "paid_at",
        "language",
        "payment_provider",
        "stripe_checkout_session_id",
        "stripe_payment_intent_id",
        "stripe_expected_amount",
        "stripe_expected_currency",
        "guest_cart_id",
        "checkout_attempt_key",
        "checkout_cart_fingerprint",
        "stripe_checkout_url",
        "checkout_processing_claim",
        "checkout_processing_started_at",
        "total_price",
    )
    list_select_related = ("user",)
    date_hierarchy = "created_at"
    list_per_page = 50

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("items")

    @admin.display(description="Total price (EUR)")
    def total_price(self, obj):
        return obj.total_price if obj and obj.pk else None


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "order",
        "product_name",
        "quantity",
        "cancelled_quantity",
        "active_quantity",
        "price",
        "total_price",
        "status",
        "cancelled_at",
        "cancelled_by",
    )
    search_fields = (
        "order__order_serial_number",
        "order__full_name",
        "product_name",
        "product__serial_number",
    )
    list_filter = ("status", "cancelled_at", "order__created_at")
    ordering = ("-id",)
    readonly_fields = ("cancelled_at", "cancelled_by", "active_quantity", "total_price")
    list_select_related = ("order", "product", "cancelled_by")
    list_per_page = 50

    @admin.display(description="Remaining quantity")
    def active_quantity(self, obj):
        return obj.active_quantity if obj and obj.pk else None

    @admin.display(description="Total price (EUR)")
    def total_price(self, obj):
        return obj.total_price if obj and obj.pk else None


@admin.register(OrderEmailOutbox)
class OrderEmailOutboxAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "order",
        "recipient",
        "status",
        "attempts",
        "created_at",
        "next_attempt_at",
        "sent_at",
        "manually_sent_at",
    )
    list_filter = ("status", "created_at", "sent_at", "manually_sent_at")
    search_fields = ("order__order_serial_number", "recipient", "subject")
    ordering = ("-created_at", "-id")
    readonly_fields = tuple(field.name for field in OrderEmailOutbox._meta.concrete_fields)
    fields = readonly_fields
    list_select_related = ("order", "manually_sent_by")
    date_hierarchy = "created_at"
    list_per_page = 50
    actions = None

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
