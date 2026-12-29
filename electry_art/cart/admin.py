from django.contrib import admin

from electry_art.cart.models import Cart, CartItem


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "created_at", "total_price")
    list_filter = ("created_at",)
    search_fields = ("user__username", "user__email")
    ordering = ("-created_at", "-id")
    readonly_fields = ("created_at", "total_price")
    list_select_related = ("user",)
    date_hierarchy = "created_at"
    list_per_page = 50

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("items__product")

    @admin.display(description="Total price (EUR)")
    def total_price(self, obj):
        return obj.total_price if obj and obj.pk else None


@admin.register(CartItem)
class CartItemAdmin(admin.ModelAdmin):
    list_display = ("id", "product", "cart", "quantity", "total_price")
    list_filter = ("cart__created_at", "product__type")
    search_fields = (
        "product__serial_number",
        "product__name",
        "product__name_en",
        "product__name_bg",
        "cart__user__username",
        "cart__user__email",
    )
    ordering = ("-id",)
    readonly_fields = ("total_price",)
    list_select_related = ("product", "cart__user")
    list_per_page = 50

    @admin.display(description="Total price (EUR)")
    def total_price(self, obj):
        return obj.total_price if obj and obj.pk else None
