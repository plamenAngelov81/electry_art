"""Issue #40: customer navigation and the two administrative return buttons."""

from decimal import Decimal
import re
from types import SimpleNamespace
from unittest.mock import patch

import stripe
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.utils.translation import override

from electry_art.cart.models import Cart, CartItem
from electry_art.cart.utils import SessionCart
from electry_art.orders.models import Order
from electry_art.products.models import Product, ProductColor, ProductMaterial, ProductType
from electry_art.user_profiles.models import Address


class CustomerBreadcrumbTests(TestCase):
    LABELS = {
        "Home": "Начало",
        "Products": "Продукти",
        "Search": "Търсене",
        "Likes": "Харесвания",
        "Cart": "Количка",
        "Checkout": "Оформяне на поръчка",
        "Guest Checkout": "Поръчка като гост",
        "My Orders": "Моите поръчки",
        "Sign In": "Вход",
        "Register": "Регистрация",
        "Payment successful": "Успешно плащане!",
        "Payment is being processed": "Плащането се обработва",
        "Payment Cancelled": "Плащането е отменено",
        "Back to panel": "Назад към панела",
    }

    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.customer = user_model.objects.create_user(
            username="breadcrumb_customer", email="breadcrumb-customer@example.com",
            password="Breadcrumb-Test-42!",
        )
        cls.staff = user_model.objects.create_user(
            username="breadcrumb_staff", email="breadcrumb-staff@example.com",
            password="Breadcrumb-Test-42!", is_staff=True,
        )
        cls.superuser = user_model.objects.create_superuser(
            username="breadcrumb_admin", email="breadcrumb-admin@example.com",
            password="Breadcrumb-Test-42!",
        )
        cls.product = Product.objects.create(
            name="Navigation product", name_en="Navigation product", name_bg="Тестов продукт",
            serial_number="NAVIGATION-40", product_image="tests/navigation.jpg",
            type=ProductType.objects.create(name="Navigation category"),
            material=ProductMaterial.objects.create(name="Navigation material"),
            color=ProductColor.objects.create(name="Navigation color"),
            size="10x10", weight="0.250", price=Decimal("2.50"), is_available=True,
        )
        cls.address = Address.objects.create(
            user=cls.customer, country="Bulgaria", town="Gabrovo",
            address="Example Street 10", phone_num="0888000000", is_default=True,
        )
        cart = Cart.objects.create(user=cls.customer)
        CartItem.objects.create(cart=cart, product=cls.product, quantity=1)
        cls.order = Order.objects.create(
            user=cls.customer, order_serial_number="ORD-NAVIGATION-40",
            full_name="Navigation Customer", user_email=cls.customer.email,
            address="Example Street 10", phone="0888000000",
            stripe_checkout_session_id="cs_navigation_customer",
            stripe_expected_amount=250, stripe_expected_currency="eur",
        )
        cls.guest_order = Order.objects.create(
            order_serial_number="ORD-NAVIGATION-GUEST-40",
            full_name="Navigation Guest", user_email="breadcrumb-guest@example.com",
            address="Example Street 10", phone="0888000000",
            stripe_checkout_session_id="cs_navigation_guest",
            stripe_expected_amount=250, stripe_expected_currency="eur",
            guest_cart_id="navigation-guest-40",
        )

    def label(self, language, key):
        return self.LABELS[key] if language == "bg" else key

    def request_page(self, language, route, *, kwargs=None, data=None, method="get"):
        with override(language):
            url = reverse(route, kwargs=kwargs)
        return getattr(self.client, method)(url, data or {}, secure=True)

    def prepare_guest_cart(self):
        session = self.client.session
        session[SessionCart.SESSION_KEY] = {str(self.product.pk): 1}
        session[SessionCart.GUEST_ID_KEY] = self.guest_order.guest_cart_id
        session.save()

    def assert_path(self, response, language, expected):
        self.assertEqual(response.status_code, 200)
        with override(language):
            breadcrumbs = response.context["breadcrumbs"]
            labels = [
                self.label(language, title) if title in self.LABELS else title
                for title, route in expected
            ]
            self.assertEqual([str(crumb["title"]) for crumb in breadcrumbs], labels)
            # All parent items must be useful, correctly localized links.
            for crumb, (_, route) in zip(breadcrumbs[:-1], expected[:-1]):
                self.assertEqual(str(crumb["url"]), reverse(route))
            nav = re.search(
                r'<nav class="breadcrumb-nav"[^>]*>.*?</nav>',
                response.content.decode(), re.S,
            )
            self.assertIsNotNone(nav)
            self.assertIn(f'<span>{escape(labels[-1])}</span>', nav.group(0))
            for (_, route), label in zip(expected[:-1], labels[:-1]):
                self.assertIn(f'<a href="{reverse(route)}">{escape(label)}</a>', nav.group(0))
            self.assertEqual(nav.group(0).count("<a "), len(expected) - 1)

    def test_sign_in_breadcrumb_on_get_and_invalid_submission(self):
        for language in ("en", "bg"):
            for method in ("get", "post"):
                with self.subTest(language=language, method=method):
                    response = self.request_page(language, "account_login", method=method)
                    self.assert_path(response, language, [
                        ("Home", "index"), ("Sign In", None),
                    ])

    def test_registration_breadcrumb_on_get_and_invalid_submission(self):
        for language in ("en", "bg"):
            for method in ("get", "post"):
                with self.subTest(language=language, method=method):
                    response = self.request_page(language, "account_register", method=method)
                    self.assert_path(response, language, [
                        ("Home", "index"), ("Register", None),
                    ])

    def test_liked_products_breadcrumb(self):
        self.client.force_login(self.customer)
        for language in ("en", "bg"):
            with self.subTest(language=language):
                self.assert_path(self.request_page(language, "wishlist"), language, [
                    ("Home", "index"), ("Likes", None),
                ])

    def test_search_breadcrumb_with_and_without_results(self):
        for language, query in (
            ("en", "Navigation product"), ("bg", "Тестов продукт"),
            ("en", "nonexistent-navigation-product"), ("bg", "няма-такъв-продукт"),
        ):
            with self.subTest(language=language, query=query):
                response = self.request_page(language, "search", data={"q": query})
                self.assert_path(response, language, [
                    ("Home", "index"), ("Products", "product list"), ("Search", None),
                ])

    def test_guest_and_registered_cart_breadcrumb(self):
        for user in (None, self.customer):
            if user:
                self.client.force_login(user)
            for language in ("en", "bg"):
                with self.subTest(language=language, registered=user is not None):
                    self.assert_path(self.request_page(language, "cart_view"), language, [
                        ("Home", "index"), ("Cart", None),
                    ])

    def test_registered_checkout_breadcrumb_on_get_and_invalid_submission(self):
        self.client.force_login(self.customer)
        for language in ("en", "bg"):
            for method in ("get", "post"):
                with self.subTest(language=language, method=method):
                    response = self.request_page(language, "checkout", method=method)
                    self.assert_path(response, language, [
                        ("Home", "index"), ("Cart", "cart_view"), ("Checkout", None),
                    ])

    def test_guest_checkout_breadcrumb_on_get_and_invalid_submission(self):
        self.prepare_guest_cart()
        for language in ("en", "bg"):
            for method in ("get", "post"):
                with self.subTest(language=language, method=method):
                    response = self.request_page(language, "guest_checkout", method=method)
                    self.assert_path(response, language, [
                        ("Home", "index"), ("Cart", "cart_view"), ("Guest Checkout", None),
                    ])

    def test_registered_checkout_breadcrumb_on_processing_errors(self):
        self.client.force_login(self.customer)
        for language in ("en", "bg"):
            for exception in (
                ValidationError("Test validation error"),
                stripe.error.StripeError("Test payment error"),
            ):
                with self.subTest(language=language, exception=type(exception).__name__):
                    with patch("electry_art.orders.views.checkout_token", side_effect=exception):
                        response = self.request_page(language, "checkout", method="post", data={
                            "delivery_address": self.address.pk,
                        })
                    self.assert_path(response, language, [
                        ("Home", "index"), ("Cart", "cart_view"), ("Checkout", None),
                    ])
                    self.assertTrue(response.context["form"].non_field_errors())

    def test_guest_checkout_breadcrumb_on_processing_errors(self):
        self.prepare_guest_cart()
        for language in ("en", "bg"):
            for exception in (
                ValidationError("Test validation error"),
                stripe.error.StripeError("Test payment error"),
            ):
                with self.subTest(language=language, exception=type(exception).__name__):
                    with patch("electry_art.orders.views.checkout_token", side_effect=exception):
                        response = self.request_page(language, "guest_checkout", method="post", data={
                            "full_name": "Navigation Guest",
                            "phone": "0888000000",
                            "email": "breadcrumb-guest@example.com",
                            "address": "Example Street 10",
                        })
                    self.assert_path(response, language, [
                        ("Home", "index"), ("Cart", "cart_view"), ("Guest Checkout", None),
                    ])
                    self.assertTrue(response.context["form"].non_field_errors())

    def test_order_history_and_customer_order_details_breadcrumb(self):
        self.client.force_login(self.customer)
        for language, prefix in (("en", "Order"), ("bg", "Поръчка")):
            with self.subTest(language=language):
                self.assert_path(self.request_page(language, "order_history"), language, [
                    ("Home", "index"), ("My Orders", None),
                ])
                response = self.request_page(
                    language, "order_detail", kwargs={"pk": self.order.pk},
                )
                self.assert_path(response, language, [
                    ("Home", "index"), ("My Orders", "order_history"),
                    (f"{prefix} {self.order.order_serial_number}", None),
                ])

    def test_staff_and_superuser_order_detail_has_no_breadcrumb(self):
        for user in (self.staff, self.superuser):
            self.client.force_login(user)
            for language in ("en", "bg"):
                with self.subTest(language=language, user=user.username):
                    response = self.request_page(
                        language, "order_detail", kwargs={"pk": self.order.pk},
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertNotContains(response, 'class="breadcrumb-nav"')

    @patch("electry_art.orders.views.stripe.checkout.Session.retrieve")
    def test_payment_result_matches_actual_database_status(self, retrieve):
        for order, user in ((self.order, self.customer), (self.guest_order, None)):
            if user is not None:
                self.client.force_login(user)
            else:
                self.client.logout()
                self.prepare_guest_cart()
            for paid in (False, True):
                order.is_paid = paid
                order.paid_at = timezone.now() if paid else None
                order.save(update_fields=["is_paid", "paid_at"])
                retrieve.return_value = SimpleNamespace(
                    client_reference_id=str(order.pk), payment_status="paid",
                )
                for language in ("en", "bg"):
                    with self.subTest(language=language, paid=paid, guest=user is None):
                        response = self.request_page(language, "stripe_payment_success", data={
                            "session_id": order.stripe_checkout_session_id,
                        })
                        title = "Payment successful" if paid else "Payment is being processed"
                        self.assert_path(response, language, [
                            ("Home", "index"), (title, None),
                        ])

    def test_cancelled_payment_breadcrumb_for_guest_and_customer(self):
        for order, user in ((self.order, self.customer), (self.guest_order, None)):
            if user is not None:
                self.client.force_login(user)
            else:
                self.client.logout()
                self.prepare_guest_cart()
            for language in ("en", "bg"):
                with self.subTest(language=language, guest=user is None):
                    response = self.request_page(
                        language, "stripe_payment_cancel", kwargs={"order_id": order.pk},
                    )
                    self.assert_path(response, language, [
                        ("Home", "index"), ("Cart", "cart_view"),
                        ("Payment Cancelled", None),
                    ])

    def test_order_lists_back_to_panel_only_for_superusers(self):
        for user in (self.staff, self.superuser):
            self.client.force_login(user)
            for language in ("en", "bg"):
                for route in ("new order", "previous-month-orders"):
                    with self.subTest(language=language, route=route, user=user.username):
                        response = self.request_page(language, route)
                        self.assertEqual(response.status_code, 200)
                        self.assertNotContains(response, 'class="breadcrumb-nav"')
                        if user.is_superuser:
                            with override(language):
                                self.assertContains(
                                    response,
                                    f'<a class="orders-back" href="{reverse("superuser_panel")}">'
                                    f'{self.label(language, "Back to panel")}</a>',
                                    html=True,
                                )
                        else:
                            self.assertNotContains(response, 'class="orders-back"')
