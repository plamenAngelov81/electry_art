from django.contrib import admin

from electry_art.products.models import (
    Like,
    Product,
    ProductColor,
    ProductMaterial,
    ProductPhoto,
    ProductType,
)


@admin.register(ProductType)
class ProductTypeAdmin(admin.ModelAdmin):
    list_display = ("id", "name_en", "name_bg", "slug")
    search_fields = ("name", "name_en", "name_bg", "slug")
    ordering = ("name_en", "id")
    readonly_fields = ("slug",)


@admin.register(ProductMaterial)
class ProductMaterialAdmin(admin.ModelAdmin):
    list_display = ("id", "name_en", "name_bg")
    search_fields = ("name", "name_en", "name_bg")
    ordering = ("name_en", "id")


@admin.register(ProductColor)
class ProductColorAdmin(admin.ModelAdmin):
    list_display = ("id", "name_en", "name_bg")
    search_fields = ("name", "name_en", "name_bg")
    ordering = ("name_en", "id")


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "serial_number",
        "name_en",
        "name_bg",
        "type",
        "price",
        "is_available",
        "date_created",
    )
    list_filter = ("is_available", "type", "material", "color", "date_created")
    search_fields = ("serial_number", "name", "name_en", "name_bg", "slug")
    ordering = ("-date_created", "-id")
    readonly_fields = ("slug", "date_created", "updated_on")
    list_select_related = ("type", "material", "color")
    date_hierarchy = "date_created"
    list_per_page = 50


@admin.register(ProductPhoto)
class ProductPhotoAdmin(admin.ModelAdmin):
    list_display = ("id", "photo_name", "product", "product_image")
    list_filter = ("product__type",)
    search_fields = ("photo_name", "product__serial_number", "product__name_en", "product__name_bg")
    ordering = ("-id",)
    list_select_related = ("product",)
    list_per_page = 50


@admin.register(Like)
class LikeAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "product", "created_at")
    list_filter = ("created_at", "product__type")
    search_fields = ("user__username", "user__email", "product__serial_number", "product__name_en", "product__name_bg")
    ordering = ("-created_at", "-id")
    readonly_fields = ("created_at",)
    list_select_related = ("user", "product")
    date_hierarchy = "created_at"
    list_per_page = 50
