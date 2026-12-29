"""Regression tests for the final BG/EN localization audit (Issue #40)."""

from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.middleware.csrf import get_token
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse
from django.utils.translation import override

from electry_art.core.breadcrumbs import Breadcrumbs
from electry_art.products.forms import ProductEditForm


class FinalLocalizationTests(SimpleTestCase):
    def render_page(self, template_name, context):
        # Render the actual template without database-backed context processors.
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        return render_to_string(template_name, {
            "request": request,
            "user": request.user,
            "csrf_token": get_token(request),
            **context,
        })

    @staticmethod
    def cart_with_product(product):
        item = SimpleNamespace(
            product=product,
            quantity=1,
            total_price=Decimal("0.00") if product is None else Decimal("1.00"),
        )
        return SimpleNamespace(
            items=SimpleNamespace(exists=True, all=[item]),
            total_price=item.total_price,
        )

    def test_deleted_product_checkout_is_localized(self):
        for language, expected, unexpected in (
            ("en", "Deleted product", "Изтрит продукт"),
            ("bg", "Изтрит продукт", "Deleted product"),
        ):
            with self.subTest(language=language), override(language):
                html = self.render_page("orders/checkout.html", {
                    "cart": self.cart_with_product(None),
                })
                self.assertIn(expected, html)
                self.assertNotIn(unexpected, html)
                self.assertIn("EUR", html)

    def test_checkout_with_existing_product_keeps_its_name(self):
        for language, name in (
            ("en", "Test product name"),
            ("bg", "Тестово име на продукт"),
        ):
            with self.subTest(language=language), override(language):
                html = self.render_page("orders/checkout.html", {
                    "cart": self.cart_with_product(SimpleNamespace(name=name)),
                })
                self.assertIn(name, html)
                self.assertNotIn("Deleted product", html)
                self.assertNotIn("Изтрит продукт", html)

    def test_missing_main_image_error_is_localized(self):
        for language, expected in (
            ("en", "A main product image is required."),
            ("bg", "Основното изображение на продукта е задължително."),
        ):
            with self.subTest(language=language), override(language):
                form = ProductEditForm()
                form.cleaned_data = {}
                with self.assertRaises(ValidationError) as error:
                    form.clean_product_image()
                self.assertEqual(error.exception.messages, [expected])

    def test_gallery_fallback_alt_is_localized_in_actual_template(self):
        product = SimpleNamespace(
            pk=42,
            name="Named product",
            product_image=SimpleNamespace(url="/media/example.png"),
            is_available=True,
            price=Decimal("1.00"),
        )
        for language, expected, unexpected in (
            ("en", "Product image", "Изображение на продукта"),
            ("bg", "Изображение на продукта", "Product image"),
        ):
            with self.subTest(language=language), override(language):
                html = self.render_page("products/product_details.html", {
                    "object": product,
                })
                self.assertIn(f'data-fallback-alt="{expected}"', html)
                self.assertNotIn(f'data-fallback-alt="{unexpected}"', html)
                self.assertIn('alt="Named product"', html)

    def test_breadcrumbs_reuse_approved_labels_and_preserve_links(self):
        for language, likes, inquiry in (
            ("en", "Likes", "Send an Inquiry"),
            ("bg", "Харесвания", "Изпрати запитване"),
        ):
            with self.subTest(language=language), override(language):
                wishlist = Breadcrumbs.wishlist()
                self.assertEqual(str(wishlist["title"]), likes)
                self.assertEqual(wishlist["url"], reverse("wishlist"))

                inquiry_create = Breadcrumbs.inquiry_create()
                self.assertEqual(str(inquiry_create["title"]), inquiry)
                self.assertEqual(inquiry_create["url"], "")
