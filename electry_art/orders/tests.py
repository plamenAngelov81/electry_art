from io import StringIO
from django.core.management import call_command
from django.core.management.base import CommandError
from unittest.mock import patch
from types import SimpleNamespace
from django.conf import settings
from decimal import Decimal
from django.core import mail
from django.test import TestCase, TransactionTestCase, Client, override_settings, SimpleTestCase
from django.urls import reverse
from django.db import IntegrityError, transaction

from datetime import timedelta
from django.utils import timezone

from .email_worker import (
    claim_next_email,
    send_claimed_email,
    mark_email_sent,
    mark_email_failed,
    process_next_email,
    recover_stale_emails,
)

from .email_outbox import enqueue_order_confirmation
from .models import Order, OrderItem, OrderEmailOutbox, OrderEmailStatus
from electry_art.cart.models import Cart, CartItem
from electry_art.user_profiles.models import UserProfile, Address
from electry_art.products.models import (Product, ProductType, ProductMaterial, ProductColor)
from smtplib import SMTPException


@override_settings(STRIPE_WEBHOOK_SECRET="test_webhook_secret", STRIPE_SECRET_KEY="sk_test_example")
class StripeWebhookTests(TestCase):

    def setUp(self):
        self.order = Order.objects.create(
            order_serial_number="ORD-TEST-000001",
            full_name="Test Customer",
            address="Test Address",
            phone="0888000000",
            user_email="test@example.com",
            is_paid=False,
            payment_provider="stripe",
            stripe_checkout_session_id="cs_test_123",
            stripe_expected_amount=3000,
            stripe_expected_currency="eur",
        )

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_paid_order_with_missing_product(self, mock_construct_event):
        OrderItem.objects.create(
            order=self.order,
            product=None,
            product_name="Deleted Test Product",
            quantity=2,
            price="15.00",
        )

        mock_construct_event.return_value = {
            "id": "evt_test_missing_product",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_123",
                    "payment_intent": "pi_test_456",
                    "amount_total": 3000,
                    "currency": "eur",
                    "mode": "payment",
                    "livemode": False,
                    "payment_status": "paid",
                    "client_reference_id": str(self.order.pk),
                    "metadata": {
                        "order_id": str(self.order.pk),
                        "order_serial_number": self.order.order_serial_number,
                    },
                }
            },
        }

        response = self.client.post(
            reverse("stripe_webhook"),
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="test_signature",
        )

        self.order.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.order.is_paid)
        self.assertIsNotNone(self.order.paid_at)
        self.assertEqual(
            self.order.stripe_payment_intent_id,
            "pi_test_456",
        )

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_paid_order_with_unavailable_product(self, mock_construct_event):
        product_type = ProductType.objects.create(name="Decorations")
        material = ProductMaterial.objects.create(name="Wood")
        color = ProductColor.objects.create(name="Brown")

        product = Product.objects.create(
            name="Test Decoration",
            serial_number="TEST-00002",
            product_image="test_images/product.jpg",
            type=product_type,
            material=material,
            color=color,
            size="10x10 cm",
            weight="0.250",
            price="15.00",
            is_available=True,
        )

        OrderItem.objects.create(
            order=self.order,
            product=product,
            product_name=product.name,
            quantity=2,
            price=product.price,
        )

        # Продуктът става недостъпен след създаване на поръчката.
        product.is_available = False
        product.save(update_fields=["is_available"])

        mock_construct_event.return_value = {
            "id": "evt_test_unavailable_product",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_123",
                    "payment_intent": "pi_test_789",
                    "amount_total": 3000,
                    "currency": "eur",
                    "mode": "payment",
                    "livemode": False,
                    "payment_status": "paid",
                    "client_reference_id": str(self.order.pk),
                    "metadata": {
                        "order_id": str(self.order.pk),
                        "order_serial_number": self.order.order_serial_number,
                    },
                }
            },
        }

        response = self.client.post(
            reverse("stripe_webhook"),
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="test_signature",
        )

        self.order.refresh_from_db()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.order.is_paid)
        self.assertIsNotNone(self.order.paid_at)
        self.assertEqual(
            self.order.stripe_payment_intent_id,
            "pi_test_789",
        )

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_rejects_wrong_session_id(self, mock_construct_event):
        mock_construct_event.return_value = {
            "id": "evt_wrong_session",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_WRONG",
                    "payment_intent": "pi_test_wrong",
                    "amount_total": 3000,
                    "currency": "eur",
                    "mode": "payment",
                    "livemode": False,
                    "payment_status": "paid",
                    "client_reference_id": str(self.order.pk),
                    "metadata": {
                        "order_id": str(self.order.pk),
                        "order_serial_number": self.order.order_serial_number,
                    },
                }
            },
        }

        response = self.client.post(
            reverse("stripe_webhook"),
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="test_signature",
        )

        self.order.refresh_from_db()

        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.order.is_paid)
        self.assertEqual(
            self.order.stripe_checkout_session_id,
            "cs_test_123",
        )


    def _post_reconciliation_event(self, mock_construct_event, **overrides):
        session = {
            "id": "cs_test_123",
            "payment_intent": "pi_test_reconcile",
            "payment_status": "paid",
            "amount_total": 3000,
            "currency": "eur",
            "mode": "payment",
            "livemode": False,
            "client_reference_id": str(self.order.pk),
            "metadata": {
                "order_id": str(self.order.pk),
                "order_serial_number": self.order.order_serial_number,
            },
        }
        session.update(overrides)
        mock_construct_event.return_value = {
            "id": "evt_reconciliation",
            "type": "checkout.session.completed",
            "data": {"object": session},
        }
        response = self.client.post(
            reverse("stripe_webhook"),
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="test_signature",
        )
        self.order.refresh_from_db()
        return response

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_rejects_wrong_amount(self, mock_construct_event):
        response = self._post_reconciliation_event(mock_construct_event, amount_total=2000)
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.order.is_paid)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_rejects_wrong_currency(self, mock_construct_event):
        response = self._post_reconciliation_event(mock_construct_event, currency="usd")
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.order.is_paid)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_rejects_wrong_mode(self, mock_construct_event):
        response = self._post_reconciliation_event(mock_construct_event, mode="subscription")
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.order.is_paid)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_rejects_wrong_order_reference(self, mock_construct_event):
        response = self._post_reconciliation_event(
            mock_construct_event, client_reference_id="99999999"
        )
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.order.is_paid)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_rejects_wrong_environment(self, mock_construct_event):
        response = self._post_reconciliation_event(mock_construct_event, livemode=True)
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.order.is_paid)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_accepts_matching_payment(self, mock_construct_event):
        response = self._post_reconciliation_event(mock_construct_event)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.order.is_paid)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_rejects_missing_expected_amount(self, mock_construct_event):
        self.order.stripe_expected_amount = None
        self.order.save(update_fields=["stripe_expected_amount"])
        response = self._post_reconciliation_event(mock_construct_event)
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.order.is_paid)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_rejects_wrong_metadata_serial(self, mock_construct_event):
        response = self._post_reconciliation_event(
            mock_construct_event,
            metadata={"order_id": str(self.order.pk), "order_serial_number": "WRONG"},
        )
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.order.is_paid)


class StripeCheckoutAmountTests(TestCase):
    """Checkout must persist the exact amount sent to Stripe, in cents."""

    def setUp(self):
        product_type = ProductType.objects.create(name="Decorations")
        material = ProductMaterial.objects.create(name="Wood")
        color = ProductColor.objects.create(name="Brown")
        self.product = Product.objects.create(
            name="Test Decoration",
            serial_number="TEST-AMOUNT-001",
            product_image="test_images/product.jpg",
            type=product_type,
            material=material,
            color=color,
            size="10x10 cm",
            weight="0.250",
            price=Decimal("12.50"),
            is_available=True,
        )

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_registered_checkout_saves_expected_amount(self, mock_create):
        mock_create.return_value = SimpleNamespace(
            id="cs_test_registered", url="https://checkout.stripe.com/test"
        )
        user = UserProfile.objects.create_user(
            username="testbuyer", email="buyer@example.com", password="test-password"
        )
        address = Address.objects.create(
            user=user,
            country="Bulgaria",
            town="Gabrovo",
            address="Test street 123",
            phone_num="0888000000",
        )
        cart = Cart.objects.create(user=user)
        CartItem.objects.create(cart=cart, product=self.product, quantity=3)
        self.client.force_login(user)

        response = self.client.post(
            reverse("checkout"), {"delivery_address": str(address.pk)}
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "https://checkout.stripe.com/test")
        order = Order.objects.get(user=user)
        self.assertEqual(order.stripe_expected_amount, 3750)
        self.assertEqual(order.stripe_expected_currency, "eur")
        self.assertEqual(order.stripe_checkout_session_id, "cs_test_registered")
        sent_items = mock_create.call_args.kwargs["line_items"]
        self.assertEqual(
            sum(item["price_data"]["unit_amount"] * item["quantity"] for item in sent_items),
            order.stripe_expected_amount,
        )

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_guest_checkout_saves_expected_amount(self, mock_create):
        mock_create.return_value = SimpleNamespace(
            id="cs_test_guest", url="https://checkout.stripe.com/test"
        )
        session = self.client.session
        session["cart"] = {str(self.product.pk): 3}
        session.save()

        response = self.client.post(
            reverse("guest_checkout"),
            {
                "full_name": "Test Customer",
                "phone": "0888000000",
                "email": "guest@example.com",
                "address": "Test street 123, Gabrovo",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "https://checkout.stripe.com/test")
        order = Order.objects.get(user__isnull=True, user_email="guest@example.com")
        self.assertEqual(order.stripe_expected_amount, 3750)
        self.assertEqual(order.stripe_expected_currency, "eur")
        self.assertEqual(order.stripe_checkout_session_id, "cs_test_guest")
        sent_items = mock_create.call_args.kwargs["line_items"]
        self.assertEqual(
            sum(item["price_data"]["unit_amount"] * item["quantity"] for item in sent_items),
            order.stripe_expected_amount,
        )


@override_settings(STRIPE_SECRET_KEY="sk_test_example")
class CheckoutIdempotencyTests(StripeCheckoutAmountTests):
    """Repeated POSTs must reuse the same order and Stripe Checkout session."""

    def _registered(self):
        user = UserProfile.objects.create_user(
            username="retrybuyer", email="retry@example.com", password="test-password"
        )
        address = Address.objects.create(
            user=user, country="Bulgaria", town="Gabrovo",
            address="Test street 123", phone_num="0888000000",
        )
        cart = Cart.objects.create(user=user)
        CartItem.objects.create(cart=cart, product=self.product, quantity=2)
        self.client.force_login(user)
        self.client.get(reverse("checkout"))
        return address, cart

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_registered_duplicate_post_reuses_session(self, mock_create):
        mock_create.return_value = SimpleNamespace(
            id="cs_retry_registered", url="https://checkout.stripe.com/retry"
        )
        address, _ = self._registered()
        url = reverse("checkout")
        first = self.client.post(url, {"delivery_address": str(address.pk)})
        second = self.client.post(url, {"delivery_address": str(address.pk)})
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(first.url, second.url)
        self.assertEqual(Order.objects.filter(user=address.user).count(), 1)
        self.assertEqual(mock_create.call_count, 1)
        self.assertTrue(mock_create.call_args.kwargs["idempotency_key"])

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_guest_duplicate_post_reuses_session(self, mock_create):
        mock_create.return_value = SimpleNamespace(
            id="cs_retry_guest", url="https://checkout.stripe.com/retry"
        )
        session = self.client.session
        session["cart"] = {str(self.product.pk): 2}
        session.save()
        url = reverse("guest_checkout")
        self.client.get(url)
        payload = {
            "full_name": "Guest Customer", "phone": "0888000000",
            "email": "retryguest@example.com", "address": "Gabrovo street 1",
        }
        first = self.client.post(url, payload)
        second = self.client.post(url, payload)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(first.url, second.url)
        self.assertEqual(Order.objects.filter(user_email=payload["email"]).count(), 1)
        self.assertEqual(mock_create.call_count, 1)

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_changed_cart_new_checkout_creates_new_attempt(self, mock_create):
        mock_create.side_effect = [
            SimpleNamespace(id="cs_first", url="https://checkout.stripe.com/first"),
            SimpleNamespace(id="cs_second", url="https://checkout.stripe.com/second"),
        ]
        address, cart = self._registered()
        url = reverse("checkout")
        self.assertEqual(self.client.post(url, {"delivery_address": str(address.pk)}).status_code, 302)
        cart_item = cart.items.get(product=self.product)
        cart_item.quantity = 3
        cart_item.save(update_fields=["quantity"])
        self.client.get(url)
        self.assertEqual(self.client.post(url, {"delivery_address": str(address.pk)}).status_code, 302)
        self.assertEqual(Order.objects.filter(user=address.user).count(), 2)
        self.assertEqual(mock_create.call_count, 2)

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_paid_order_allows_new_checkout(self, mock_create):
        mock_create.side_effect = [
            SimpleNamespace(id="cs_paid_first", url="https://checkout.stripe.com/first"),
            SimpleNamespace(id="cs_paid_second", url="https://checkout.stripe.com/second"),
        ]
        address, _ = self._registered()
        url = reverse("checkout")
        self.client.post(url, {"delivery_address": str(address.pk)})
        order = Order.objects.get(user=address.user)
        order.is_paid = True
        order.save(update_fields=["is_paid"])
        self.client.get(url)
        self.client.post(url, {"delivery_address": str(address.pk)})
        self.assertEqual(Order.objects.filter(user=address.user).count(), 2)
        self.assertEqual(mock_create.call_count, 2)


@override_settings(STRIPE_SECRET_KEY="sk_test_example")
class CheckoutTransactionBoundaryTests(CheckoutIdempotencyTests):
    """The Stripe request must happen after local checkout locks commit."""

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_registered_stripe_call_outside_checkout_atomic(self, mock_create):
        from django.db import connection
        address, _ = self._registered()
        initial_depth = len(connection.savepoint_ids)

        def fake_stripe(**kwargs):
            self.assertEqual(len(connection.savepoint_ids), initial_depth)
            order = Order.objects.get(user=address.user)
            self.assertTrue(order.checkout_processing_claim)
            self.assertEqual(order.stripe_expected_amount, 2500)
            return SimpleNamespace(id="cs_outside_reg", url="https://checkout.stripe.com/outside")

        mock_create.side_effect = fake_stripe
        response = self.client.post(reverse("checkout"), {"delivery_address": str(address.pk)})
        self.assertEqual(response.status_code, 302)
        order = Order.objects.get(user=address.user)
        self.assertEqual(order.checkout_processing_claim, "")

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_guest_stripe_call_outside_checkout_atomic(self, mock_create):
        from django.db import connection
        session = self.client.session
        session["cart"] = {str(self.product.pk): 2}
        session.save()
        initial_depth = len(connection.savepoint_ids)

        def fake_stripe(**kwargs):
            self.assertEqual(len(connection.savepoint_ids), initial_depth)
            order = Order.objects.get(user_email="guest9@example.com")
            self.assertTrue(order.checkout_processing_claim)
            return SimpleNamespace(id="cs_outside_guest", url="https://checkout.stripe.com/outside")

        mock_create.side_effect = fake_stripe
        response = self.client.post(reverse("guest_checkout"), {
            "full_name": "Guest", "phone": "0888000000",
            "email": "guest9@example.com", "address": "Gabrovo",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Order.objects.get(user_email="guest9@example.com").checkout_processing_claim, "")

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_second_post_during_stripe_call_is_rejected_without_duplicate(self, mock_create):
        address, _ = self._registered()
        responses = []

        def fake_stripe(**kwargs):
            responses.append(self.client.post(reverse("checkout"), {
                "delivery_address": str(address.pk),
            }))
            return SimpleNamespace(id="cs_inflight", url="https://checkout.stripe.com/inflight")

        mock_create.side_effect = fake_stripe
        response = self.client.post(reverse("checkout"), {"delivery_address": str(address.pk)})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(responses[0].status_code, 409)
        self.assertEqual(Order.objects.filter(user=address.user).count(), 1)
        self.assertEqual(mock_create.call_count, 1)

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_stripe_failure_can_retry_same_order(self, mock_create):
        import stripe
        address, _ = self._registered()
        mock_create.side_effect = [
            stripe.error.APIConnectionError("Network unavailable"),
            SimpleNamespace(id="cs_retry_after_error", url="https://checkout.stripe.com/recovered"),
        ]
        first = self.client.post(reverse("checkout"), {"delivery_address": str(address.pk)})
        self.assertEqual(first.status_code, 200)
        second = self.client.post(reverse("checkout"), {"delivery_address": str(address.pk)})
        self.assertEqual(second.status_code, 302)
        self.assertEqual(Order.objects.filter(user=address.user).count(), 1)
        self.assertEqual(mock_create.call_count, 2)
        self.assertEqual(mock_create.call_args_list[0].kwargs["idempotency_key"],
                         mock_create.call_args_list[1].kwargs["idempotency_key"])


@override_settings(STRIPE_WEBHOOK_SECRET="test_webhook_secret", STRIPE_SECRET_KEY="sk_test_example")
class PaidCartPreservationTests(StripeWebhookTests):
    """Regression checks for audit finding 10."""

    def _product(self, serial):
        pt, _ = ProductType.objects.get_or_create(name="Paid Cart Test Type")
        material, _ = ProductMaterial.objects.get_or_create(name="Paid Cart Test Material")
        color, _ = ProductColor.objects.get_or_create(name="Paid Cart Test Color")
        return Product.objects.create(
            name=serial, serial_number=serial, type=pt, material=material,
            product_image="test_images/product.jpg",
            color=color, size="10x10", weight="0.250", price=Decimal("15.00"),
            is_available=True,
        )

    def _paid_webhook(self, mock_event):
        return self._post_reconciliation_event(mock_event)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_paid_order_preserves_new_products_and_extra_quantities(self, mock_event):
        user = UserProfile.objects.create_user(username="cartbuyer", password="password")
        self.order.user = user
        self.order.save(update_fields=["user"])
        purchased = self._product("PURCHASED-10")
        added = self._product("ADDED-10")
        OrderItem.objects.create(order=self.order, product=purchased, product_name=purchased.name, quantity=2, price="15.00")
        cart = Cart.objects.create(user=user)
        CartItem.objects.create(cart=cart, product=purchased, quantity=5)
        CartItem.objects.create(cart=cart, product=added, quantity=4)
        response = self._paid_webhook(mock_event)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(CartItem.objects.get(cart=cart, product=purchased).quantity, 3)
        self.assertEqual(CartItem.objects.get(cart=cart, product=added).quantity, 4)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_paid_order_removes_exactly_purchased_quantity(self, mock_event):
        user = UserProfile.objects.create_user(username="cartbuyer2", password="password")
        self.order.user = user
        self.order.save(update_fields=["user"])
        product = self._product("PURCHASED-EXACT-10")
        OrderItem.objects.create(order=self.order, product=product, product_name=product.name, quantity=2, price="15.00")
        cart = Cart.objects.create(user=user)
        CartItem.objects.create(cart=cart, product=product, quantity=2)
        self.assertEqual(self._paid_webhook(mock_event).status_code, 200)
        self.assertFalse(CartItem.objects.filter(cart=cart, product=product).exists())

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_replayed_webhook_does_not_deduct_twice(self, mock_event):
        user = UserProfile.objects.create_user(username="cartbuyer3", password="password")
        self.order.user = user
        self.order.save(update_fields=["user"])
        product = self._product("PURCHASED-REPLAY-10")
        OrderItem.objects.create(order=self.order, product=product, product_name=product.name, quantity=2, price="15.00")
        cart = Cart.objects.create(user=user)
        CartItem.objects.create(cart=cart, product=product, quantity=5)
        self.assertEqual(self._paid_webhook(mock_event).status_code, 200)
        self.assertEqual(self._paid_webhook(mock_event).status_code, 200)
        self.assertEqual(CartItem.objects.get(cart=cart, product=product).quantity, 3)

    def test_guest_paid_cart_deduction_runs_once(self):
        from electry_art.orders.views import subtract_purchased_from_guest_cart
        from django.test import RequestFactory
        from django.contrib.sessions.middleware import SessionMiddleware
        product = self._product("GUEST-PURCHASED-10")
        added = self._product("GUEST-ADDED-10")
        OrderItem.objects.create(order=self.order, product=product, product_name=product.name, quantity=2, price="15.00")
        request = RequestFactory().get("/")
        middleware = SessionMiddleware(lambda r: None)
        middleware.process_request(request)
        request.session["cart"] = {str(product.pk): 5, str(added.pk): 1}
        request.session["electryart_guest_cart_id"] = "guest-deduction-test"
        self.order.guest_cart_id = "guest-deduction-test"
        self.order.is_paid = True
        self.order.save(update_fields=["guest_cart_id", "is_paid"])
        self.assertTrue(subtract_purchased_from_guest_cart(request, self.order))
        self.assertEqual(request.session["cart"], {str(product.pk): 3, str(added.pk): 1})
        self.assertFalse(subtract_purchased_from_guest_cart(request, self.order))
        self.assertEqual(request.session["cart"][str(product.pk)], 3)


@override_settings(STRIPE_WEBHOOK_SECRET="test_webhook_secret", STRIPE_SECRET_KEY="sk_test_example")
class GuestCartReconciliationTests(TestCase):
    """Guest cart reconciles from paid orders without visiting Stripe success URL."""

    def setUp(self):
        from electry_art.cart.utils import SessionCart
        from django.test import RequestFactory
        from django.contrib.sessions.middleware import SessionMiddleware
        self.request = RequestFactory().get('/')
        SessionMiddleware(lambda request: None).process_request(self.request)
        self.cart = SessionCart(self.request)
        product_type = ProductType.objects.create(name="Guest Cart Type")
        material = ProductMaterial.objects.create(name="Guest Cart Material")
        color = ProductColor.objects.create(name="Guest Cart Color")
        self.product = Product.objects.create(
            name="Guest Cart Product", serial_number="GUEST-CART-11",
            product_image="test_images/product.jpg",
            type=product_type, material=material, color=color,
            size="10x10 cm", weight="0.250", price=Decimal("15.00"),
            is_available=True,
        )
        self.cart.add(self.product.pk, 5)
        self.order = Order.objects.create(
            order_serial_number="ORD-GUEST-11", full_name="Guest", address="Gabrovo",
            phone="0888000000", user_email="guest11@example.com",
            guest_cart_id=self.cart.guest_cart_id, is_paid=False,
            stripe_checkout_session_id="cs_guest_11", stripe_expected_amount=3000,
            stripe_expected_currency="eur",
        )
        OrderItem.objects.create(
            order=self.order, product=self.product, product_name=self.product.name,
            quantity=2, price="15.00",
        )

    def _webhook(self, mock_event):
        mock_event.return_value = {
            "id": "evt_guest_11", "type": "checkout.session.completed",
            "data": {"object": {
                "id": "cs_guest_11", "payment_intent": "pi_guest_11",
                "payment_status": "paid", "amount_total": 3000, "currency": "eur",
                "mode": "payment", "livemode": False,
                "client_reference_id": str(self.order.pk),
                "metadata": {"order_id": str(self.order.pk),
                             "order_serial_number": self.order.order_serial_number},
            }},
        }
        return self.client.post(reverse('stripe_webhook'), data=b'{}',
                                content_type='application/json',
                                HTTP_STRIPE_SIGNATURE='test_signature')

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_webhook_paid_without_success_page_reconciles_on_next_cart_access(self, mock_event):
        from electry_art.cart.utils import SessionCart
        self.assertEqual(self._webhook(mock_event).status_code, 200)
        self.order.refresh_from_db()
        self.assertTrue(self.order.is_paid)
        self.assertEqual(SessionCart(self.request).cart[str(self.product.pk)], 3)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_repeated_webhook_and_cart_access_do_not_deduct_twice(self, mock_event):
        from electry_art.cart.utils import SessionCart
        self.assertEqual(self._webhook(mock_event).status_code, 200)
        self.assertEqual(self._webhook(mock_event).status_code, 200)
        self.assertEqual(SessionCart(self.request).cart[str(self.product.pk)], 3)
        self.assertEqual(SessionCart(self.request).cart[str(self.product.pk)], 3)

    @patch("electry_art.orders.views.stripe.Webhook.construct_event")
    def test_new_quantities_after_payment_are_preserved(self, mock_event):
        from electry_art.cart.utils import SessionCart
        self.assertEqual(self._webhook(mock_event).status_code, 200)
        self.assertEqual(SessionCart(self.request).cart[str(self.product.pk)], 3)
        SessionCart(self.request).add(self.product.pk, 4)
        self.assertEqual(SessionCart(self.request).cart[str(self.product.pk)], 7)


class OrderItemCancellationTests(TestCase):
    """Regression checks for cancellation validation and quantity bounds."""

    def setUp(self):
        self.staff = UserProfile.objects.create_user(
            username="cancel_staff_17", email="cancel_staff_17@example.com", password="test-password", is_staff=True,
        )
        self.customer = UserProfile.objects.create_user(
            username="cancel_customer_17", email="cancel_customer_17@example.com", password="test-password",
        )
        self.order = Order.objects.create(
            order_serial_number="ORD-CANCEL-17", full_name="Customer",
            address="Gabrovo", phone="0888000000", is_paid=True,
        )
        self.item = OrderItem.objects.create(
            order=self.order, product_name="Cancellation test product",
            quantity=5, price=Decimal("10.00"),
        )
        self.url = reverse("cancel_order_item", kwargs={"pk": self.item.pk})
        self.client.force_login(self.staff)

    def test_partial_then_full_cancellation(self):
        from .models import OrderItemStatus
        response = self.client.post(self.url, {"cancel_quantity": "3"})
        self.assertRedirects(response, reverse("order_edit", kwargs={"pk": self.order.pk}), fetch_redirect_response=False)
        self.item.refresh_from_db()
        self.assertEqual(self.item.cancelled_quantity, 3)
        self.assertEqual(self.item.status, OrderItemStatus.ACTIVE)
        self.assertEqual(self.item.cancelled_by, self.staff)
        self.assertIsNotNone(self.item.cancelled_at)
        self.client.post(self.url, {"cancel_quantity": "2"})
        self.item.refresh_from_db()
        self.assertEqual(self.item.cancelled_quantity, 5)
        self.assertEqual(self.item.status, OrderItemStatus.CANCELLED)

    def test_invalid_and_excessive_quantities_leave_item_unchanged(self):
        for value in ("abc", "", "0", "-1", "6"):
            with self.subTest(value=value):
                response = self.client.post(self.url, {"cancel_quantity": value})
                self.assertEqual(response.status_code, 302)
                self.item.refresh_from_db()
                self.assertEqual(self.item.cancelled_quantity, 0)

    def test_second_request_revalidates_remaining_quantity(self):
        self.client.post(self.url, {"cancel_quantity": "3"})
        self.client.post(self.url, {"cancel_quantity": "3"})
        self.item.refresh_from_db()
        self.assertEqual(self.item.cancelled_quantity, 3)

    def test_non_staff_cannot_cancel(self):
        self.client.force_login(self.customer)
        response = self.client.post(self.url, {"cancel_quantity": "1"})
        self.assertEqual(response.status_code, 403)
        self.item.refresh_from_db()
        self.assertEqual(self.item.cancelled_quantity, 0)

    def test_database_rejects_cancelled_quantity_above_quantity(self):
        from django.db import IntegrityError, transaction
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OrderItem.objects.filter(pk=self.item.pk).update(cancelled_quantity=6)
        self.item.refresh_from_db()
        self.assertEqual(self.item.cancelled_quantity, 0)


class OrderItemCancellationConcurrencyTests(TransactionTestCase):
    """Exercise two real PostgreSQL connections through the cancellation view."""

    def test_simultaneous_cancellations_do_not_exceed_remaining_quantity(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from django.db import connection, close_old_connections
        from .models import OrderItemStatus

        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row-level locking is required")

        staff = UserProfile.objects.create_user(
            username="concurrency_staff_17",
            email="concurrency_staff_17@example.com",
            password="test-password",
            is_staff=True,
        )
        order = Order.objects.create(
            order_serial_number="ORD-CONCURRENT-17",
            full_name="Concurrent Customer",
            address="Gabrovo",
            phone="0888000000",
            is_paid=True,
        )
        item = OrderItem.objects.create(
            order=order,
            product_name="Concurrency test product",
            quantity=5,
            price=Decimal("10.00"),
        )
        url = reverse("cancel_order_item", kwargs={"pk": item.pk})

        # Hold the first transaction open after its UPDATE but before COMMIT.
        # The second request must wait for the row lock and then revalidate.
        first_saved = threading.Event()
        release_first = threading.Event()
        second_started = threading.Event()
        second_finished = threading.Event()
        original_save = OrderItem.save

        def delayed_save(instance, *args, **kwargs):
            result = original_save(instance, *args, **kwargs)
            if threading.current_thread().name == "cancel-first":
                first_saved.set()
                if not release_first.wait(timeout=10):
                    raise AssertionError("Timed out waiting to release first transaction")
            return result

        def submit_cancel(started=None, finished=None):
            close_old_connections()
            try:
                client = Client()
                client.force_login(staff)
                if started is not None:
                    started.set()
                response = client.post(url, {"cancel_quantity": "3"})
                return response.status_code
            finally:
                if finished is not None:
                    finished.set()
                connection.close()

        from unittest.mock import patch as mock_patch
        with mock_patch.object(OrderItem, "save", delayed_save):
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="cancel") as pool:
                # Executor thread names are 'cancel_0' etc., so set the
                # first worker name explicitly for the controlled pause.
                def first_request():
                    threading.current_thread().name = "cancel-first"
                    return submit_cancel()

                first = pool.submit(first_request)
                try:
                    self.assertTrue(first_saved.wait(timeout=10), "First transaction never reached save")
                    second = pool.submit(submit_cancel, second_started, second_finished)
                    self.assertTrue(second_started.wait(timeout=5), "Second request did not start")
                    self.assertFalse(
                        second_finished.wait(timeout=0.3),
                        "Second request completed while the first held the row lock",
                    )
                finally:
                    release_first.set()
                self.assertEqual(first.result(timeout=10), 302)
                self.assertEqual(second.result(timeout=10), 302)

        item.refresh_from_db()
        self.assertEqual(item.cancelled_quantity, 3)
        self.assertEqual(item.active_quantity, 2)
        self.assertEqual(item.status, OrderItemStatus.ACTIVE)


class OrderItemCancellationPropertyTests(SimpleTestCase):
    def test_not_cancelled(self):
        item = OrderItem(quantity=5, cancelled_quantity=0)
        self.assertFalse(item.is_cancelled)
        self.assertFalse(item.is_partially_cancelled)
        self.assertEqual(item.active_quantity, 5)

    def test_partially_cancelled(self):
        item = OrderItem(quantity=5, cancelled_quantity=2)
        self.assertFalse(item.is_cancelled)
        self.assertTrue(item.is_partially_cancelled)
        self.assertEqual(item.active_quantity, 3)

    def test_fully_cancelled(self):
        item = OrderItem(quantity=5, cancelled_quantity=5)
        self.assertTrue(item.is_cancelled)
        self.assertFalse(item.is_partially_cancelled)
        self.assertEqual(item.active_quantity, 0)


class OrderFulfilmentPaymentGuardTests(TestCase):
    """Staff may not accept or ship an order until payment is confirmed."""

    def setUp(self):
        self.staff = UserProfile.objects.create_user(
            username="fulfilment_staff_19", email="fulfilment_staff_19@example.com",
            password="test-password", is_staff=True,
        )
        self.client.force_login(self.staff)
        self.order = Order.objects.create(
            order_serial_number="ORD-FULFILMENT-19", full_name="Customer",
            user_email="customer19@example.com", phone="0888000000",
            address="Gabrovo", is_paid=False,
        )
        self.url = reverse("order_edit", kwargs={"pk": self.order.pk})

    def submit(self, *, accepted=False, sent=False, name="Customer"):
        data = {
            "full_name": name, "user_email": "customer19@example.com",
            "phone": "0888000000", "address": "Gabrovo",
        }
        if accepted:
            data["is_accepted"] = "on"
        if sent:
            data["is_sent"] = "on"
        return self.client.post(self.url, data)

    def test_unpaid_order_cannot_be_accepted(self):
        response = self.submit(accepted=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Payment must be confirmed")
        self.order.refresh_from_db()
        self.assertFalse(self.order.is_accepted)
        self.assertFalse(self.order.is_sent)

    def test_unpaid_order_cannot_be_shipped(self):
        response = self.submit(sent=True)
        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertFalse(self.order.is_accepted)
        self.assertFalse(self.order.is_sent)

    def test_unpaid_order_contact_details_remain_editable(self):
        response = self.submit(name="Updated Customer")
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.full_name, "Updated Customer")
        self.assertFalse(self.order.is_accepted)

    def test_paid_order_can_be_accepted(self):
        self.order.is_paid = True
        self.order.save(update_fields=["is_paid"])
        response = self.submit(accepted=True)
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertTrue(self.order.is_accepted)
        self.assertFalse(self.order.is_sent)

    def test_paid_order_shipping_automatically_accepts(self):
        self.order.is_paid = True
        self.order.save(update_fields=["is_paid"])
        response = self.submit(sent=True)
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertTrue(self.order.is_accepted)
        self.assertTrue(self.order.is_sent)

    def test_unpaid_order_status_is_rejected_even_after_stale_form_load(self):
        self.order.is_paid = True
        self.order.save(update_fields=["is_paid"])
        self.client.get(self.url)
        self.order.is_paid = False
        self.order.save(update_fields=["is_paid"])
        response = self.submit(sent=True)
        self.assertEqual(response.status_code, 200)
        self.order.refresh_from_db()
        self.assertFalse(self.order.is_accepted)
        self.assertFalse(self.order.is_sent)


class OrderQuantityIssue32Tests(TestCase):
    def setUp(self):
        self.order = Order.objects.create(order_serial_number="ORD-QTY32", full_name="Test", address="Gabrovo", phone="0888000000")
        self.item = OrderItem.objects.create(order=self.order, product_name="Test", quantity=5, price=Decimal("10.00"))

    def test_database_rejects_invalid_quantity_status_combinations(self):
        from django.db import IntegrityError, transaction
        for quantity, cancelled, status in ((0, 0, "active"), (-1, 0, "active"), (5, -1, "active"), (5, 6, "cancelled"), (5, 5, "active"), (5, 2, "cancelled"), (5, 0, "unknown")):
            with self.subTest(quantity=quantity, cancelled=cancelled, status=status), self.assertRaises(IntegrityError), transaction.atomic():
                OrderItem.objects.filter(pk=self.item.pk).update(quantity=quantity, cancelled_quantity=cancelled, status=status)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 5)
        self.assertEqual(self.item.cancelled_quantity, 0)
        self.assertEqual(self.item.status, "active")

    def test_database_accepts_valid_partial_and_full_cancellation(self):
        for cancelled, status, total in ((0, "active", "50.00"), (2, "active", "30.00"), (5, "cancelled", "0.00")):
            with self.subTest(cancelled=cancelled):
                OrderItem.objects.filter(pk=self.item.pk).update(cancelled_quantity=cancelled, status=status)
                self.assertEqual(self.order.total_price, Decimal(total))


@override_settings(
    STRIPE_WEBHOOK_SECRET="test_webhook_secret",
    STRIPE_SECRET_KEY="sk_test_example",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    SITE_BASE_URL="https://example.com",
)
class OrderEmailOutboxIssue34Tests(TestCase):

    def setUp(self):
        self.order = Order.objects.create(
            order_serial_number="ORD-TEST-OUTBOX-001",
            full_name="Test Customer",
            address="Test Address",
            phone="0888000000",
            user_email="customer@example.com",
            is_paid=False,
            payment_provider="stripe",
            stripe_checkout_session_id="cs_test_outbox",
            stripe_expected_amount=15000,
            stripe_expected_currency="eur",
        )

    def _post_webhook(self, **overrides):
        session = {
            "id": "cs_test_outbox",
            "payment_intent": "pi_test_outbox",
            "amount_total": 15000,
            "currency": "eur",
            "mode": "payment",
            "livemode": False,
            "payment_status": "paid",
            "client_reference_id": str(self.order.pk),
            "metadata": {
                "order_id": str(self.order.pk),
                "order_serial_number": (
                    self.order.order_serial_number
                ),
            },
        }

        session.update(overrides)

        with patch(
            "electry_art.orders.views.stripe.Webhook.construct_event"
        ) as mock_event:
            mock_event.return_value = {
                "id": "evt_test_outbox",
                "type": "checkout.session.completed",
                "data": {"object": session},
            }

            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("stripe_webhook"),
                    data=b"{}",
                    content_type="application/json",
                    HTTP_STRIPE_SIGNATURE="test_signature",
                )

        self.order.refresh_from_db()
        return response

    def test_paid_order_creates_pending_email(self):
        response = self._post_webhook()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.order.is_paid)

        outbox = OrderEmailOutbox.objects.get(
            order=self.order
        )

        self.assertEqual(
            outbox.status,
            OrderEmailStatus.PENDING,
        )

        self.assertEqual(outbox.attempts, 0)
        self.assertEqual(
            outbox.recipient,
            self.order.user_email,
        )
        self.assertIn("150.00 EUR", outbox.message)
        self.assertIsNotNone(outbox.next_attempt_at)
        self.assertIsNone(outbox.sent_at)

        # Webhook must not send email directly.
        self.assertEqual(len(mail.outbox), 0)

    def test_duplicate_webhook_does_not_duplicate_email(self):
        first_response = self._post_webhook()
        second_response = self._post_webhook()

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)

        self.assertEqual(
            OrderEmailOutbox.objects.filter(
                order=self.order
            ).count(),
            1,
        )

    def test_unpaid_session_does_not_create_email(self):
        response = self._post_webhook(
            payment_status="unpaid"
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.order.is_paid)

        self.assertFalse(
            OrderEmailOutbox.objects.filter(
                order=self.order
            ).exists()
        )

    def test_invalid_payment_does_not_create_email(self):
        response = self._post_webhook(
            amount_total=10000
        )

        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.order.is_paid)

        self.assertFalse(
            OrderEmailOutbox.objects.filter(
                order=self.order
            ).exists()
        )

    def test_outbox_failure_rolls_back_payment(self):
        with patch(
            "electry_art.orders.views.enqueue_order_confirmation",
            side_effect=RuntimeError("Simulated outbox failure"),
        ):
            response = self._post_webhook()

        self.assertEqual(response.status_code, 500)
        self.assertFalse(self.order.is_paid)
        self.assertIsNone(self.order.paid_at)

        self.assertFalse(
            OrderEmailOutbox.objects.filter(
                order=self.order
            ).exists()
        )

    def test_guest_confirmation_has_no_order_link(self):
        response = self._post_webhook()

        self.assertEqual(response.status_code, 200)

        outbox = OrderEmailOutbox.objects.get(
            order=self.order
        )

        self.assertNotIn(
            "[ View order ]",
            outbox.message,
        )

    def test_registered_confirmation_has_order_link(self):
        user = UserProfile.objects.create_user(
            username="outboxcustomer",
            email="customer@example.com",
            password="test-password",
        )

        self.order.user = user
        self.order.save(update_fields=["user"])

        response = self._post_webhook()

        self.assertEqual(response.status_code, 200)

        outbox = OrderEmailOutbox.objects.get(
            order=self.order
        )

        expected_url = (
            "https://example.com"
            + reverse(
                "order_detail",
                kwargs={"pk": self.order.pk},
            )
        )

        self.assertIn(expected_url, outbox.message)

    def test_enqueue_preserves_original_email(self):
        response = self._post_webhook()
        self.assertEqual(response.status_code, 200)

        original = OrderEmailOutbox.objects.get(
            order=self.order
        )

        original_message = original.message

        self.order.full_name = "Changed Customer"
        self.order.save(update_fields=["full_name"])

        outbox, created = enqueue_order_confirmation(
            self.order
        )

        self.assertFalse(created)
        self.assertEqual(outbox.pk, original.pk)
        self.assertEqual(
            outbox.message,
            original_message,
        )

    def test_database_prevents_duplicate_outbox(self):
        response = self._post_webhook()
        self.assertEqual(response.status_code, 200)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OrderEmailOutbox.objects.create(
                    order=self.order,
                    recipient="customer@example.com",
                    subject="Duplicate confirmation",
                    message="Duplicate message",
                )

    def test_partial_cancellation_preserves_original_email(self):
        item = OrderItem.objects.create(
            order=self.order,
            product=None,
            product_name="Test Product",
            quantity=3,
            price=Decimal("50.00"),
        )

        self.assertEqual(
            self.order.total_price,
            Decimal("150.00"),
        )

        response = self._post_webhook()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.order.is_paid)

        outbox = OrderEmailOutbox.objects.get(
            order=self.order
        )

        original_message = outbox.message

        self.assertIn(
            "Total amount: 150.00 EUR",
            original_message,
        )

        # Simulate partial cancellation.
        item.cancelled_quantity = 1
        item.save(update_fields=["cancelled_quantity"])

        self.order.refresh_from_db()
        outbox.refresh_from_db()

        self.assertEqual(
            self.order.total_price,
            Decimal("100.00"),
        )

        self.assertEqual(
            self.order.stripe_expected_amount,
            15000,
        )

        self.assertEqual(
            outbox.message,
            original_message,
        )

        self.assertIn(
            "Total amount: 150.00 EUR",
            outbox.message,
        )

        self.assertEqual(
            outbox.status,
            OrderEmailStatus.PENDING,
        )

    def test_failure_after_outbox_creation_rolls_back_both(self):

        def simulate_cart_failure(order):
            # Verify that both changes exist inside
            # the active transaction before raising.
            self.assertTrue(
                Order.objects.get(pk=order.pk).is_paid
            )

            self.assertTrue(
                OrderEmailOutbox.objects.filter(
                    order=order
                ).exists()
            )

            raise RuntimeError(
                "Simulated failure after outbox creation"
            )

        with patch(
            "electry_art.orders.views."
            "subtract_purchased_from_registered_cart",
            side_effect=simulate_cart_failure,
        ) as mock_subtract:

            response = self._post_webhook()

        mock_subtract.assert_called_once()

        self.assertEqual(response.status_code, 500)

        self.order.refresh_from_db()

        self.assertFalse(self.order.is_paid)
        self.assertIsNone(self.order.paid_at)
        self.assertIsNone(
            self.order.stripe_payment_intent_id
        )

        self.assertFalse(
            OrderEmailOutbox.objects.filter(
                order=self.order
            ).exists()
        )

        self.assertEqual(len(mail.outbox), 0)

        # Stripe retries the webhook after the failure.
        retry_response = self._post_webhook()

        self.assertEqual(
            retry_response.status_code,
            200,
        )

        self.assertTrue(self.order.is_paid)

        self.assertEqual(
            OrderEmailOutbox.objects.filter(
                order=self.order
            ).count(),
            1,
        )


@override_settings(ORDER_EMAIL_MAX_ATTEMPTS=7)
class OrderEmailClaimIssue34Tests(TestCase):

    def setUp(self):
        self.now = timezone.now()
        self.order_counter = 0

    def _create_task(self, **overrides):
        self.order_counter += 1

        order = Order.objects.create(
            order_serial_number=(
                f"ORD-TEST-CLAIM-{self.order_counter}"
            ),
            full_name="Test Customer",
            address="Test Address",
            phone="0888000000",
            user_email="customer@example.com",
            is_paid=True,
            paid_at=self.now,
            stripe_expected_amount=15000,
            stripe_expected_currency="eur",
        )

        defaults = {
            "order": order,
            "recipient": order.user_email,
            "subject": "Test order confirmation",
            "message": "Test email message",
            "status": OrderEmailStatus.PENDING,
            "attempts": 0,
            "next_attempt_at": self.now,
        }

        defaults.update(overrides)

        return OrderEmailOutbox.objects.create(**defaults)

    def test_no_available_tasks(self):
        self.assertIsNone(claim_next_email())

    def test_claim_pending_task(self):
        task = self._create_task()

        claimed = claim_next_email()

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.pk, task.pk)

        task.refresh_from_db()

        self.assertEqual(
            task.status,
            OrderEmailStatus.PROCESSING,
        )
        self.assertEqual(task.attempts, 1)
        self.assertTrue(task.processing_claim)
        self.assertEqual(len(task.processing_claim), 32)

        self.assertEqual(
            task.processing_claim,
            claimed.processing_claim,
        )

        self.assertIsNotNone(task.processing_started_at)
        self.assertIsNotNone(task.last_attempt_at)

        self.assertEqual(
            task.processing_started_at,
            task.last_attempt_at,
        )

        self.assertIsNone(task.next_attempt_at)
        self.assertIsNone(task.sent_at)

    def test_processing_task_cannot_be_claimed_again(self):
        task = self._create_task()

        first_claim = claim_next_email()
        second_claim = claim_next_email()

        self.assertIsNotNone(first_claim)
        self.assertIsNone(second_claim)

        task.refresh_from_db()

        self.assertEqual(task.attempts, 1)
        self.assertEqual(
            task.processing_claim,
            first_claim.processing_claim,
        )

    def test_future_task_is_not_claimed(self):
        task = self._create_task(
            next_attempt_at=self.now + timedelta(hours=1),
        )

        self.assertIsNone(claim_next_email())

        task.refresh_from_db()

        self.assertEqual(
            task.status,
            OrderEmailStatus.PENDING,
        )
        self.assertEqual(task.attempts, 0)
        self.assertEqual(task.processing_claim, "")

    def test_due_retry_task_can_be_claimed(self):
        task = self._create_task(
            status=OrderEmailStatus.RETRY,
            attempts=2,
            last_attempt_at=self.now - timedelta(minutes=10),
            last_error="ConnectionRefusedError",
        )

        claimed = claim_next_email()

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.pk, task.pk)

        task.refresh_from_db()

        self.assertEqual(
            task.status,
            OrderEmailStatus.PROCESSING,
        )
        self.assertEqual(task.attempts, 3)
        self.assertTrue(task.processing_claim)
        self.assertIsNone(task.next_attempt_at)

    def test_sent_task_is_not_claimed(self):
        task = self._create_task(
            status=OrderEmailStatus.SENT,
            attempts=1,
            last_attempt_at=self.now,
            sent_at=self.now,
            next_attempt_at=None,
        )

        self.assertIsNone(claim_next_email())

        task.refresh_from_db()

        self.assertEqual(task.status, OrderEmailStatus.SENT)
        self.assertEqual(task.attempts, 1)

    def test_failed_task_is_not_claimed(self):
        task = self._create_task(
            status=OrderEmailStatus.FAILED,
            attempts=7,
            last_attempt_at=self.now,
            next_attempt_at=None,
            last_error="ConnectionRefusedError",
        )

        self.assertIsNone(claim_next_email())

        task.refresh_from_db()

        self.assertEqual(
            task.status,
            OrderEmailStatus.FAILED,
        )
        self.assertEqual(task.attempts, 7)

    def test_exhausted_task_is_not_claimed(self):
        task = self._create_task(
            status=OrderEmailStatus.RETRY,
            attempts=6,
            last_attempt_at=self.now - timedelta(hours=24),
            last_error="ConnectionRefusedError",
        )

        with self.settings(ORDER_EMAIL_MAX_ATTEMPTS=6):
            self.assertIsNone(claim_next_email())

        task.refresh_from_db()

        self.assertEqual(task.attempts, 6)
        self.assertEqual(
            task.status,
            OrderEmailStatus.RETRY,
        )

    def test_oldest_due_task_is_claimed_first(self):
        newer = self._create_task(
            next_attempt_at=self.now - timedelta(minutes=1),
        )

        older = self._create_task(
            next_attempt_at=self.now - timedelta(minutes=10),
        )

        first = claim_next_email()
        second = claim_next_email()

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)

        self.assertEqual(first.pk, older.pk)
        self.assertEqual(second.pk, newer.pk)

        self.assertNotEqual(
            first.processing_claim,
            second.processing_claim,
        )

        self.assertIsNone(claim_next_email())


@override_settings(
    ORDER_EMAIL_MAX_ATTEMPTS=7,
    DEFAULT_FROM_EMAIL="shop@example.com",
)
class OrderEmailSuccessIssue34Tests(TestCase):

    def setUp(self):
        self.now = timezone.now()

        self.order = Order.objects.create(
            order_serial_number="ORD-TEST-SMTP-001",
            full_name="Test Customer",
            address="Test Address",
            phone="0888000000",
            user_email="customer@example.com",
            is_paid=True,
            paid_at=self.now,
            stripe_expected_amount=15000,
            stripe_expected_currency="eur",
        )

        self.task = OrderEmailOutbox.objects.create(
            order=self.order,
            recipient=self.order.user_email,
            subject="Test order confirmation",
            message="Your order has been received.",
            status=OrderEmailStatus.PENDING,
            attempts=0,
            next_attempt_at=self.now,
        )

    @patch(
        "electry_art.orders.email_worker.send_mail",
        return_value=1,
    )
    def test_send_claimed_email(self, mock_send_mail):
        claimed = claim_next_email()

        self.assertIsNotNone(claimed)

        send_claimed_email(claimed)

        mock_send_mail.assert_called_once_with(
            subject=self.task.subject,
            message=self.task.message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[self.task.recipient],
            fail_silently=False,
        )

        self.task.refresh_from_db()

        self.assertEqual(
            self.task.status,
            OrderEmailStatus.PROCESSING,
        )
        self.assertIsNone(self.task.sent_at)

    def test_mark_email_sent(self):
        claimed = claim_next_email()

        self.assertIsNotNone(claimed)
        self.assertTrue(mark_email_sent(claimed))

        self.task.refresh_from_db()

        self.assertEqual(
            self.task.status,
            OrderEmailStatus.SENT,
        )
        self.assertEqual(self.task.attempts, 1)
        self.assertIsNotNone(self.task.sent_at)
        self.assertIsNotNone(self.task.last_attempt_at)

        self.assertGreaterEqual(
            self.task.sent_at,
            self.task.last_attempt_at,
        )

        self.assertIsNone(self.task.next_attempt_at)
        self.assertIsNone(self.task.processing_started_at)
        self.assertEqual(self.task.processing_claim, "")
        self.assertEqual(self.task.last_error, "")

    @patch(
        "electry_art.orders.email_worker.send_mail",
        return_value=1,
    )
    def test_process_next_email_success(self, mock_send_mail):
        self.assertTrue(process_next_email())

        mock_send_mail.assert_called_once()

        self.task.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(
            self.task.status,
            OrderEmailStatus.SENT,
        )
        self.assertEqual(self.task.attempts, 1)
        self.assertIsNotNone(self.task.sent_at)
        self.assertIsNone(self.task.next_attempt_at)
        self.assertIsNone(self.task.processing_started_at)
        self.assertEqual(self.task.processing_claim, "")
        self.assertEqual(self.task.last_error, "")

        self.assertTrue(self.order.is_paid)
        self.assertEqual(self.order.paid_at, self.now)

    @patch(
        "electry_art.orders.email_worker.send_mail",
        return_value=1,
    )
    def test_sent_email_is_not_processed_again(
        self, mock_send_mail
    ):
        self.assertTrue(process_next_email())

        self.task.refresh_from_db()
        original_sent_at = self.task.sent_at

        self.assertFalse(process_next_email())

        mock_send_mail.assert_called_once()

        self.task.refresh_from_db()

        self.assertEqual(
            self.task.status,
            OrderEmailStatus.SENT,
        )
        self.assertEqual(self.task.attempts, 1)
        self.assertEqual(
            self.task.sent_at,
            original_sent_at,
        )

    @patch("electry_art.orders.email_worker.send_mail")
    def test_worker_without_available_tasks(
        self, mock_send_mail
    ):
        self.task.delete()

        self.assertFalse(process_next_email())

        mock_send_mail.assert_not_called()


@override_settings(
    ORDER_EMAIL_MAX_ATTEMPTS=7,
    ORDER_EMAIL_RETRY_DELAYS=(
        60,
        300,
        900,
        3600,
        21600,
        86400,
    ),
    DEFAULT_FROM_EMAIL="shop@example.com",
)
class OrderEmailRetryIssue34Tests(TestCase):

    def setUp(self):
        self.now = timezone.now()

        self.order = Order.objects.create(
            order_serial_number="ORD-TEST-RETRY-001",
            full_name="Test Customer",
            address="Test Address",
            phone="0888000000",
            user_email="customer@example.com",
            is_paid=True,
            paid_at=self.now,
            stripe_expected_amount=15000,
            stripe_expected_currency="eur",
        )

        self.task = OrderEmailOutbox.objects.create(
            order=self.order,
            recipient=self.order.user_email,
            subject="Test order confirmation",
            message="Your order has been received.",
            status=OrderEmailStatus.PENDING,
            attempts=0,
            next_attempt_at=self.now,
        )

    def _assert_payment_unchanged(self):
        self.order.refresh_from_db()

        self.assertTrue(self.order.is_paid)
        self.assertEqual(self.order.paid_at, self.now)
        self.assertEqual(
            self.order.stripe_expected_amount,
            15000,
        )

    def _assert_retry_state(self, error_type):
        self.task.refresh_from_db()

        self.assertEqual(
            self.task.status,
            OrderEmailStatus.RETRY,
        )

        self.assertEqual(self.task.attempts, 1)
        self.assertEqual(self.task.last_error, error_type)

        self.assertIsNotNone(self.task.last_attempt_at)
        self.assertIsNotNone(self.task.next_attempt_at)

        self.assertGreaterEqual(
            self.task.next_attempt_at,
            self.task.last_attempt_at + timedelta(seconds=60),
        )

        self.assertIsNone(self.task.processing_started_at)
        self.assertEqual(self.task.processing_claim, "")
        self.assertIsNone(self.task.sent_at)

        self._assert_payment_unchanged()

    @patch(
        "electry_art.orders.email_worker.send_mail",
        side_effect=ConnectionRefusedError(
            "Connection refused"
        ),
    )
    def test_connection_refused_schedules_retry(self, mock_send_mail):
        self.assertTrue(process_next_email())

        mock_send_mail.assert_called_once()

        self._assert_retry_state(
            "ConnectionRefusedError"
        )

    @patch(
        "electry_art.orders.email_worker.send_mail",
        side_effect=TimeoutError("SMTP timeout"),
    )
    def test_timeout_schedules_retry(self, mock_send_mail):
        self.assertTrue(process_next_email())

        mock_send_mail.assert_called_once()

        self._assert_retry_state("TimeoutError")

    @patch(
        "electry_art.orders.email_worker.send_mail",
        side_effect=SMTPException("SMTP error"),
    )
    def test_smtp_exception_schedules_retry(self, mock_send_mail):
        self.assertTrue(process_next_email())

        mock_send_mail.assert_called_once()

        self._assert_retry_state("SMTPException")

    @patch(
        "electry_art.orders.email_worker.send_mail",
        return_value=0,
    )
    def test_zero_sent_count_schedules_retry(self, mock_send_mail):
        self.assertTrue(process_next_email())

        mock_send_mail.assert_called_once()

        self._assert_retry_state("RuntimeError")

    @patch("electry_art.orders.email_worker.send_mail")
    def test_invalid_recipient_marks_task_failed(self, mock_send_mail):
        self.task.recipient = "invalid-email"
        self.task.save(update_fields=["recipient"])
        self.assertTrue(process_next_email())
        mock_send_mail.assert_not_called()
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, OrderEmailStatus.FAILED,)
        self.assertEqual(self.task.attempts, 1)
        self.assertEqual(self.task.last_error, "ValidationError",)
        self.assertIsNone(self.task.next_attempt_at)
        self.assertIsNone(self.task.processing_started_at)
        self.assertEqual(self.task.processing_claim, "")
        self.assertIsNone(self.task.sent_at)
        self._assert_payment_unchanged()

    @patch(
        "electry_art.orders.email_worker.send_mail",
        side_effect=ConnectionRefusedError(
            "Connection refused"
        ),
    )
    def test_retry_is_not_processed_before_due_time(self, mock_send_mail):
        self.assertTrue(process_next_email())
        self._assert_retry_state("ConnectionRefusedError")
        original_next_attempt = self.task.next_attempt_at
        self.assertFalse(process_next_email())
        mock_send_mail.assert_called_once()
        self.task.refresh_from_db()
        self.assertEqual(self.task.attempts, 1)
        self.assertEqual(self.task.status, OrderEmailStatus.RETRY,)
        self.assertEqual(self.task.next_attempt_at, original_next_attempt,)

    @patch(
        "electry_art.orders.email_worker.send_mail",
        side_effect=[
            ConnectionRefusedError("Connection refused"),
            1,
        ],
    )
    def test_successful_retry_after_smtp_failure(self, mock_send_mail):
        self.assertTrue(process_next_email())
        self._assert_retry_state("ConnectionRefusedError")
        # Simulate the retry time having arrived.
        self.task.next_attempt_at = (timezone.now() - timedelta(seconds=1))
        self.task.save(update_fields=["next_attempt_at"])
        self.assertTrue(process_next_email())
        self.assertEqual(mock_send_mail.call_count, 2)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, OrderEmailStatus.SENT,)
        self.assertEqual(self.task.attempts, 2)
        self.assertIsNotNone(self.task.sent_at)
        self.assertIsNone(self.task.next_attempt_at)
        self.assertIsNone(self.task.processing_started_at)
        self.assertEqual(self.task.processing_claim, "")
        self.assertEqual(self.task.last_error, "")
        self._assert_payment_unchanged()
        self.assertFalse(process_next_email())
        self.assertEqual(mock_send_mail.call_count, 2)



@override_settings(
    ORDER_EMAIL_MAX_ATTEMPTS=7,
    ORDER_EMAIL_RETRY_DELAYS=(
        60,
        300,
        900,
        3600,
        21600,
        86400,
    ),
    DEFAULT_FROM_EMAIL="shop@example.com",
)
class OrderEmailExhaustionIssue34Tests(TestCase):

    def setUp(self):
        self.now = timezone.now()

        self.order = Order.objects.create(
            order_serial_number="ORD-TEST-EXHAUSTION-001",
            full_name="Test Customer",
            address="Test Address",
            phone="0888000000",
            user_email="customer@example.com",
            is_paid=True,
            paid_at=self.now,
            stripe_expected_amount=15000,
            stripe_expected_currency="eur",
        )

        self.task = OrderEmailOutbox.objects.create(
            order=self.order,
            recipient=self.order.user_email,
            subject="Test order confirmation",
            message="Your order has been received.",
            status=OrderEmailStatus.PENDING,
            attempts=0,
            next_attempt_at=self.now,
        )

    def _assert_payment_unchanged(self):
        self.order.refresh_from_db()

        self.assertTrue(self.order.is_paid)
        self.assertEqual(self.order.paid_at, self.now)
        self.assertEqual(
            self.order.stripe_expected_amount,
            15000,
        )

    def _assert_claim_released(self):
        self.assertIsNone(
            self.task.processing_started_at
        )
        self.assertEqual(
            self.task.processing_claim,
            "",
        )

    def test_exact_retry_intervals(self):
        expected_delays = (
            60,
            300,
            900,
            3600,
            21600,
            86400,
        )

        current_time = self.now

        for attempt, delay in enumerate(
            expected_delays,
            start=1,
        ):
            with self.subTest(attempt=attempt):

                with patch(
                    "electry_art.orders.email_worker.timezone.now",
                    return_value=current_time,
                ):
                    claimed = claim_next_email()

                    self.assertIsNotNone(claimed)
                    self.assertEqual(
                        claimed.attempts,
                        attempt,
                    )

                    self.assertTrue(
                        mark_email_failed(
                            claimed,
                            ConnectionRefusedError(
                                "Connection refused"
                            ),
                        )
                    )

                self.task.refresh_from_db()

                expected_next_attempt = (
                    current_time
                    + timedelta(seconds=delay)
                )

                self.assertEqual(
                    self.task.status,
                    OrderEmailStatus.RETRY,
                )

                self.assertEqual(
                    self.task.attempts,
                    attempt,
                )

                self.assertEqual(
                    self.task.last_attempt_at,
                    current_time,
                )

                self.assertEqual(
                    self.task.next_attempt_at,
                    expected_next_attempt,
                )

                self.assertEqual(
                    self.task.last_error,
                    "ConnectionRefusedError",
                )

                self.assertIsNone(self.task.sent_at)
                self._assert_claim_released()

                current_time = expected_next_attempt

        self.assertEqual(
            current_time - self.now,
            timedelta(hours=31, minutes=21),
        )

        self._assert_payment_unchanged()

    @patch(
        "electry_art.orders.email_worker.send_mail",
        side_effect=ConnectionRefusedError(
            "Connection refused"
        ),
    )
    def test_seven_failures_mark_task_failed(
        self, mock_send_mail
    ):
        current_time = self.now

        for attempt in range(1, 8):

            with self.subTest(attempt=attempt):

                with patch(
                    "electry_art.orders.email_worker.timezone.now",
                    return_value=current_time,
                ):
                    self.assertTrue(
                        process_next_email()
                    )
                self.task.refresh_from_db()
                self.assertEqual(
                    self.task.attempts,
                    attempt,
                )
                self.assertIsNone(self.task.sent_at)
                self._assert_claim_released()
                if attempt < 7:
                    self.assertEqual(
                        self.task.status,
                        OrderEmailStatus.RETRY,
                    )

                    self.assertIsNotNone(
                        self.task.next_attempt_at
                    )

                    current_time = (
                        self.task.next_attempt_at
                    )

                else:
                    self.assertEqual(
                        self.task.status,
                        OrderEmailStatus.FAILED,
                    )

                    self.assertIsNone(
                        self.task.next_attempt_at
                    )

        self.assertEqual(mock_send_mail.call_count, 7)
        self.assertEqual(
            self.task.last_error,
            "ConnectionRefusedError",
        )
        self.assertTrue(
            OrderEmailOutbox.objects.filter(
                pk=self.task.pk
            ).exists()
        )
        self._assert_payment_unchanged()

    @patch(
        "electry_art.orders.email_worker.send_mail",
        return_value=1,
    )
    def test_seventh_attempt_can_succeed(
        self, mock_send_mail
    ):
        self.task.status = OrderEmailStatus.RETRY
        self.task.attempts = 6
        self.task.last_attempt_at = (
            self.now - timedelta(hours=24)
        )
        self.task.last_error = (
            "ConnectionRefusedError"
        )
        self.task.save(
            update_fields=[
                "status",
                "attempts",
                "last_attempt_at",
                "last_error",
            ]
        )

        self.assertTrue(process_next_email())
        mock_send_mail.assert_called_once()
        self.task.refresh_from_db()
        self.assertEqual(
            self.task.status,
            OrderEmailStatus.SENT,
        )
        self.assertEqual(self.task.attempts, 7)
        self.assertIsNotNone(self.task.sent_at)
        self.assertIsNone(self.task.next_attempt_at)
        self.assertEqual(self.task.last_error, "")
        self._assert_claim_released()
        self._assert_payment_unchanged()

    @patch("electry_art.orders.email_worker.send_mail")
    def test_failed_task_never_gets_eighth_attempt(self, mock_send_mail):
        self.task.status = OrderEmailStatus.FAILED
        self.task.attempts = 7
        self.task.last_attempt_at = self.now
        self.task.next_attempt_at = None
        self.task.last_error = ("ConnectionRefusedError")
        self.task.save(
            update_fields=[
                "status",
                "attempts",
                "last_attempt_at",
                "next_attempt_at",
                "last_error",
            ]
        )
        future_time = (
            self.now + timedelta(days=30)
        )
        with patch("electry_art.orders.email_worker.timezone.now", return_value=future_time,):
            self.assertFalse(process_next_email())
        mock_send_mail.assert_not_called()
        self.task.refresh_from_db()
        self.assertEqual(
            self.task.status,
            OrderEmailStatus.FAILED,
        )
        self.assertEqual(self.task.attempts, 7)
        self.assertEqual(
            self.task.last_attempt_at,
            self.now,
        )
        self.assertIsNone(self.task.next_attempt_at)
        self.assertIsNone(self.task.sent_at)
        self.assertEqual(
            self.task.last_error,
            "ConnectionRefusedError",
        )
        self._assert_claim_released()
        self._assert_payment_unchanged()



@override_settings(
    ORDER_EMAIL_MAX_ATTEMPTS=7,
    ORDER_EMAIL_RETRY_DELAYS=(
        60,
        300,
        900,
        3600,
        21600,
        86400,
    ),
    ORDER_EMAIL_PROCESSING_TIMEOUT=300,
    DEFAULT_FROM_EMAIL="shop@example.com",
)
class OrderEmailCrashRecoveryIssue34Tests(TestCase):

    def setUp(self):
        self.now = timezone.now()

        self.order = Order.objects.create(
            order_serial_number="ORD-TEST-RECOVERY-001",
            full_name="Test Customer",
            address="Test Address",
            phone="0888000000",
            user_email="customer@example.com",
            is_paid=True,
            paid_at=self.now,
            stripe_expected_amount=15000,
            stripe_expected_currency="eur",
        )

        self.task = OrderEmailOutbox.objects.create(
            order=self.order,
            recipient=self.order.user_email,
            subject="Test order confirmation",
            message="Your order has been received.",
            status=OrderEmailStatus.PENDING,
            attempts=0,
            next_attempt_at=self.now,
        )

    def _claim_task(self, previous_attempts=0):
        if previous_attempts:
            self.task.status = OrderEmailStatus.RETRY
            self.task.attempts = previous_attempts
            self.task.last_attempt_at = (
                self.now - timedelta(days=1)
            )
            self.task.last_error = "ConnectionRefusedError"

            self.task.save(
                update_fields=[
                    "status",
                    "attempts",
                    "last_attempt_at",
                    "last_error",
                ]
            )

        with patch(
            "electry_art.orders.email_worker.timezone.now",
            return_value=self.now,
        ):
            claimed = claim_next_email()

        self.assertIsNotNone(claimed)

        return claimed

    def _recover_at(self, recovery_time):
        with patch(
            "electry_art.orders.email_worker.timezone.now",
            return_value=recovery_time,
        ):
            return recover_stale_emails()

    def _assert_payment_unchanged(self):
        self.order.refresh_from_db()

        self.assertTrue(self.order.is_paid)
        self.assertEqual(self.order.paid_at, self.now)
        self.assertEqual(
            self.order.stripe_expected_amount,
            15000,
        )

    def _assert_claim_released(self):
        self.assertIsNone(
            self.task.processing_started_at
        )
        self.assertEqual(
            self.task.processing_claim,
            "",
        )

    def _assert_retry_state(
        self,
        attempts,
        expected_next_attempt,
    ):
        self.task.refresh_from_db()

        self.assertEqual(
            self.task.status,
            OrderEmailStatus.RETRY,
        )

        self.assertEqual(
            self.task.attempts,
            attempts,
        )

        self.assertEqual(
            self.task.last_error,
            "EmailProcessingTimeoutError",
        )

        self.assertEqual(
            self.task.next_attempt_at,
            expected_next_attempt,
        )

        self.assertEqual(
            self.task.last_attempt_at,
            self.now,
        )

        self.assertIsNone(self.task.sent_at)
        self._assert_claim_released()
        self._assert_payment_unchanged()

    def test_no_stale_tasks(self):
        recovery_time = (
            self.now + timedelta(hours=1)
        )

        self.assertEqual(
            self._recover_at(recovery_time),
            0,
        )

        self.task.refresh_from_db()

        self.assertEqual(
            self.task.status,
            OrderEmailStatus.PENDING,
        )
        self.assertEqual(self.task.attempts, 0)
        self.assertEqual(
            self.task.next_attempt_at,
            self.now,
        )

    def test_processing_task_before_timeout_is_unchanged(self):
        claimed = self._claim_task()

        recovery_time = (
            self.now + timedelta(seconds=299)
        )

        self.assertEqual(
            self._recover_at(recovery_time),
            0,
        )

        self.task.refresh_from_db()

        self.assertEqual(
            self.task.status,
            OrderEmailStatus.PROCESSING,
        )

        self.assertEqual(self.task.attempts, 1)

        self.assertEqual(
            self.task.processing_claim,
            claimed.processing_claim,
        )

        self.assertEqual(
            self.task.processing_started_at,
            self.now,
        )

        self.assertIsNone(self.task.next_attempt_at)

    def test_task_is_recovered_at_exact_timeout(self):
        self._claim_task()

        recovery_time = (
            self.now + timedelta(seconds=300)
        )

        self.assertEqual(
            self._recover_at(recovery_time),
            1,
        )

        self._assert_retry_state(
            attempts=1,
            expected_next_attempt=(
                recovery_time + timedelta(seconds=60)
            ),
        )

    def test_crash_during_third_attempt(self):
        self._claim_task(previous_attempts=2)

        recovery_time = (
            self.now + timedelta(seconds=300)
        )

        self.assertEqual(
            self._recover_at(recovery_time),
            1,
        )

        self._assert_retry_state(
            attempts=3,
            expected_next_attempt=(
                recovery_time + timedelta(minutes=15)
            ),
        )

    def test_crash_during_seventh_attempt_marks_failed(self):
        self._claim_task(previous_attempts=6)
        recovery_time = (
            self.now + timedelta(seconds=300)
        )

        self.assertEqual(
            self._recover_at(recovery_time),
            1,
        )

        self.task.refresh_from_db()
        self.assertEqual(
            self.task.status,
            OrderEmailStatus.FAILED,
        )

        self.assertEqual(self.task.attempts, 7)
        self.assertEqual(
            self.task.last_error,
            "EmailProcessingTimeoutError",
        )

        self.assertIsNone(self.task.next_attempt_at)
        self.assertIsNone(self.task.sent_at)
        self._assert_claim_released()
        self._assert_payment_unchanged()

    @patch(
        "electry_art.orders.email_worker.send_mail",
        return_value=1,
    )
    def test_recovered_task_can_be_sent(self, mock_send_mail):
        self._claim_task()
        recovery_time = (self.now + timedelta(seconds=300))
        self.assertEqual(self._recover_at(recovery_time),1,)
        retry_time = (recovery_time + timedelta(seconds=60))
        self._assert_retry_state(attempts=1, expected_next_attempt=retry_time,)

        with patch(
            "electry_art.orders.email_worker.timezone.now",
            return_value=retry_time - timedelta(seconds=1),
        ):
            self.assertFalse(process_next_email())
        mock_send_mail.assert_not_called()

        with patch(
            "electry_art.orders.email_worker.timezone.now",
            return_value=retry_time,
        ):
            self.assertTrue(process_next_email())
        mock_send_mail.assert_called_once()
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, OrderEmailStatus.SENT,)
        self.assertEqual(self.task.attempts, 2)
        self.assertEqual(self.task.sent_at, retry_time)
        self.assertEqual(self.task.last_error, "")
        self.assertIsNone(self.task.next_attempt_at)
        self._assert_claim_released()
        self._assert_payment_unchanged()

    def test_recovery_does_not_process_task_twice(self):
        self._claim_task()
        recovery_time = (self.now + timedelta(seconds=300))
        self.assertEqual(self._recover_at(recovery_time),1,)
        self.task.refresh_from_db()
        original_next_attempt = (self.task.next_attempt_at)
        self.assertEqual(self._recover_at(recovery_time + timedelta(seconds=10)),0,)
        self._assert_retry_state(
            attempts=1,
            expected_next_attempt=original_next_attempt,
        )

@override_settings(
    ORDER_EMAIL_MAX_ATTEMPTS=7,
    ORDER_EMAIL_RETRY_DELAYS=(60, 300, 900, 3600, 21600, 86400),
    ORDER_EMAIL_PROCESSING_TIMEOUT=300,
    DEFAULT_FROM_EMAIL="shop@example.com",
)
class OrderEmailStaleClaimIssue34Tests(TestCase):
    """An expired worker must not overwrite a recovered or reclaimed task."""

    def setUp(self):
        self.now = timezone.now()
        self.order = Order.objects.create(
            order_serial_number="ORD-TEST-STALE-001",
            full_name="Test Customer",
            address="Test Address",
            phone="0888000000",
            user_email="customer@example.com",
            is_paid=True,
            paid_at=self.now,
            stripe_expected_amount=15000,
            stripe_expected_currency="eur",
        )
        self.task = OrderEmailOutbox.objects.create(
            order=self.order,
            recipient=self.order.user_email,
            subject="Test order confirmation",
            message="Your order has been received.",
            status=OrderEmailStatus.PENDING,
            attempts=0,
            next_attempt_at=self.now,
        )
        self.original_order = Order.objects.values().get(pk=self.order.pk)

        with patch(
            "electry_art.orders.email_worker.timezone.now",
            return_value=self.now,
        ):
            self.old_claim = claim_next_email()

        self.assertIsNotNone(self.old_claim)
        self.assertEqual(self.old_claim.pk, self.task.pk)
        self.assertTrue(self.old_claim.processing_claim)
        self.assertEqual(self.old_claim.attempts, 1)

        self.recovery_time = self.now + timedelta(seconds=300)
        with patch(
            "electry_art.orders.email_worker.timezone.now",
            return_value=self.recovery_time,
        ):
            self.assertEqual(recover_stale_emails(), 1)

        self.task.refresh_from_db()
        self.assertEqual(self.task.status, OrderEmailStatus.RETRY)
        self.assertEqual(self.task.processing_claim, "")
        self.assertEqual(self.task.attempts, 1)
        self.retry_time = self.recovery_time + timedelta(seconds=60)
        self.assertEqual(self.task.next_attempt_at, self.retry_time)

    def _snapshot(self):
        return OrderEmailOutbox.objects.values().get(pk=self.task.pk)

    def _assert_unchanged(self, before):
        self.assertEqual(self._snapshot(), before)
        self.assertEqual(
            Order.objects.values().get(pk=self.order.pk),
            self.original_order,
        )

    def _reclaim_task(self):
        with patch(
            "electry_art.orders.email_worker.timezone.now",
            return_value=self.retry_time,
        ):
            claimed = claim_next_email()

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.pk, self.task.pk)
        self.assertEqual(claimed.status, OrderEmailStatus.PROCESSING)
        self.assertEqual(claimed.attempts, 2)
        self.assertTrue(claimed.processing_claim)
        self.assertNotEqual(
            claimed.processing_claim,
            self.old_claim.processing_claim,
        )
        return claimed

    def test_stale_claim_cannot_mark_sent_after_recovery(self):
        before = self._snapshot()
        self.assertFalse(mark_email_sent(self.old_claim))
        self._assert_unchanged(before)

    def test_stale_claim_cannot_mark_failed_after_recovery(self):
        before = self._snapshot()
        self.assertFalse(
            mark_email_failed(self.old_claim, SMTPException("Old worker failed"))
        )
        self._assert_unchanged(before)

    def test_stale_claim_cannot_mark_sent_after_reclaim(self):
        self._reclaim_task()
        before = self._snapshot()
        self.assertFalse(mark_email_sent(self.old_claim))
        self._assert_unchanged(before)

    def test_stale_claim_cannot_mark_failed_after_reclaim(self):
        self._reclaim_task()
        before = self._snapshot()
        self.assertFalse(
            mark_email_failed(self.old_claim, SMTPException("Old worker failed"))
        )
        self._assert_unchanged(before)

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_process_next_email_skips_smtp_when_claim_is_lost(self, mock_send_mail):
        self._reclaim_task()
        before = self._snapshot()

        # Simulate a worker resuming with the object it originally claimed.
        with patch(
            "electry_art.orders.email_worker.claim_next_email",
            return_value=self.old_claim,
        ):
            with self.assertLogs("electryart.orders", level="WARNING") as logs:
                self.assertTrue(process_next_email())

        mock_send_mail.assert_not_called()
        self.assertTrue(any("ORDER_EMAIL_CLAIM_LOST" in line for line in logs.output))
        self._assert_unchanged(before)

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_new_worker_can_finish_after_stale_worker_interference(self, mock_send_mail):
        new_claim = self._reclaim_task()
        before = self._snapshot()
        self.assertFalse(mark_email_sent(self.old_claim))
        self.assertFalse(
            mark_email_failed(self.old_claim, SMTPException("Old worker failed"))
        )
        self._assert_unchanged(before)

        with patch(
            "electry_art.orders.email_worker.claim_next_email",
            return_value=new_claim,
        ), patch(
            "electry_art.orders.email_worker.timezone.now",
            return_value=self.retry_time,
        ):
            self.assertTrue(process_next_email())

        mock_send_mail.assert_called_once()
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, OrderEmailStatus.SENT)
        self.assertEqual(self.task.attempts, 2)
        self.assertEqual(self.task.sent_at, self.retry_time)
        self.assertEqual(self.task.processing_claim, "")
        self.assertIsNone(self.task.processing_started_at)
        self.assertIsNone(self.task.next_attempt_at)
        self.assertEqual(self.task.last_error, "")

        # Even after successful completion, the old worker cannot change the row.
        before = self._snapshot()
        self.assertFalse(mark_email_sent(self.old_claim))
        self.assertFalse(
            mark_email_failed(self.old_claim, SMTPException("Late failure"))
        )
        self._assert_unchanged(before)


@override_settings(
    ORDER_EMAIL_MAX_ATTEMPTS=7,
    ORDER_EMAIL_RETRY_DELAYS=(60, 300, 900, 3600, 21600, 86400),
    ORDER_EMAIL_PROCESSING_TIMEOUT=300,
    DEFAULT_FROM_EMAIL="shop@example.com",
)
class OrderEmailConcurrencyIssue34Tests(TransactionTestCase):
    """Exercise concurrent workers using independent PostgreSQL connections."""

    def setUp(self):
        from django.db import connection

        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row-level locking is required")
        self.now = timezone.now()
        self.order_counter = 0

    def _create_task(self):
        self.order_counter += 1
        order = Order.objects.create(
            order_serial_number=f"ORD-TEST-CONCURRENT-{self.order_counter}",
            full_name="Test Customer",
            address="Test Address",
            phone="0888000000",
            user_email=f"customer{self.order_counter}@example.com",
            is_paid=True,
            paid_at=self.now,
            stripe_expected_amount=15000,
            stripe_expected_currency="eur",
        )
        return OrderEmailOutbox.objects.create(
            order=order,
            recipient=order.user_email,
            subject="Test order confirmation",
            message="Your order has been received.",
            status=OrderEmailStatus.PENDING,
            attempts=0,
            next_attempt_at=self.now,
        )

    @staticmethod
    def _run_worker(action, barrier=None):
        from django.db import connection, close_old_connections

        close_old_connections()
        try:
            # Bound database waits so a locking regression cannot hang the suite.
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
                cursor.execute("SET statement_timeout = '15s'")
            if barrier is not None:
                barrier.wait(timeout=15)
            return action()
        finally:
            connection.close()

    def _run_concurrently(self, action, workers):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        barrier = Barrier(workers)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(self._run_worker, action, barrier)
                for _ in range(workers)
            ]
            return [future.result(timeout=60) for future in futures]

    def _assert_claims(self, tasks, results):
        claimed = [result for result in results if result is not None]
        self.assertCountEqual(
            [result.pk for result in claimed],
            [task.pk for task in tasks],
        )
        tokens = [result.processing_claim for result in claimed]
        self.assertEqual(len(set(tokens)), len(tasks))
        for result in claimed:
            self.assertTrue(result.processing_claim)
            self.assertEqual(len(result.processing_claim), 32)
            stored = OrderEmailOutbox.objects.get(pk=result.pk)
            self.assertEqual(stored.status, OrderEmailStatus.PROCESSING)
            self.assertEqual(stored.attempts, 1)
            self.assertEqual(stored.processing_claim, result.processing_claim)
            self.assertIsNone(stored.next_attempt_at)
            self.assertIsNotNone(stored.processing_started_at)
            self.assertIsNone(stored.sent_at)
        self._assert_payments_unchanged()

    def _assert_payments_unchanged(self):
        self.assertEqual(Order.objects.count(), self.order_counter)
        self.assertEqual(Order.objects.filter(
            is_paid=True, paid_at=self.now,
            stripe_expected_amount=15000, stripe_expected_currency="eur",
        ).count(), self.order_counter)

    def test_two_workers_claim_one_task_only_once(self):
        task = self._create_task()
        results = self._run_concurrently(claim_next_email, 2)
        self.assertEqual(results.count(None), 1)
        self._assert_claims([task], results)

    def test_two_workers_claim_different_tasks(self):
        tasks = [self._create_task() for _ in range(2)]
        results = self._run_concurrently(claim_next_email, 2)
        self._assert_claims(tasks, results)

    def test_locked_task_is_skipped_before_lock_is_released(self):
        from concurrent.futures import ThreadPoolExecutor

        locked = self._create_task()
        available = self._create_task()
        # The main connection holds the first row lock until the worker returns.
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                OrderEmailOutbox.objects.select_for_update().get(pk=locked.pk)
                future = pool.submit(self._run_worker, claim_next_email)
                claimed = future.result(timeout=20)
                self.assertIsNotNone(claimed)
                self.assertEqual(claimed.pk, available.pk)
                locked.refresh_from_db()
                self.assertEqual(locked.status, OrderEmailStatus.PENDING)
                self.assertEqual(locked.attempts, 0)
                self.assertEqual(locked.processing_claim, "")
        self._assert_claims([available], [claimed])
        remaining = claim_next_email()
        self.assertIsNotNone(remaining)
        self.assertEqual(remaining.pk, locked.pk)
        self._assert_claims([locked, available], [remaining, claimed])

    def test_five_workers_claim_one_task_only_once(self):
        task = self._create_task()
        results = self._run_concurrently(claim_next_email, 5)
        self.assertEqual(results.count(None), 4)
        self._assert_claims([task], results)

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_five_workers_process_ten_tasks_without_duplicates(self, mock_send_mail):
        from threading import Barrier
        from django.db import connection

        tasks = [self._create_task() for _ in range(10)]
        first_send_barrier = Barrier(5)
        from threading import local
        worker_state = local()

        def fake_send(**kwargs):
            # All five workers must reach SMTP with independent claimed tasks.
            self.assertFalse(connection.in_atomic_block)
            if not getattr(worker_state, "first_send_done", False):
                worker_state.first_send_done = True
                first_send_barrier.wait(timeout=15)
            return 1

        mock_send_mail.side_effect = fake_send

        def drain_queue():
            processed = 0
            # Bound the loop in case a regression repeatedly claims a sent task.
            for _ in range(11):
                if not process_next_email():
                    return processed
                processed += 1
            raise AssertionError("Worker did not drain the queue")

        results = self._run_concurrently(drain_queue, 5)
        self.assertEqual(sum(results), 10)
        self.assertTrue(all(count >= 1 for count in results))
        self.assertEqual(mock_send_mail.call_count, 10)
        self.assertCountEqual(
            [call.kwargs["recipient_list"][0] for call in mock_send_mail.call_args_list],
            [task.recipient for task in tasks],
        )
        for task in tasks:
            task.refresh_from_db()
            self.assertEqual(task.status, OrderEmailStatus.SENT)
            self.assertEqual(task.attempts, 1)
            self.assertIsNotNone(task.sent_at)
            self.assertIsNone(task.next_attempt_at)
            self.assertIsNone(task.processing_started_at)
            self.assertEqual(task.processing_claim, "")
            self.assertEqual(task.last_error, "")
        self._assert_payments_unchanged()

    def test_two_workers_recover_stale_task_only_once(self):
        task = self._create_task()
        with patch("electry_art.orders.email_worker.timezone.now", return_value=self.now):
            claimed = claim_next_email()
        self.assertIsNotNone(claimed)
        recovery_time = self.now + timedelta(seconds=300)
        with patch("electry_art.orders.email_worker.timezone.now", return_value=recovery_time):
            results = self._run_concurrently(recover_stale_emails, 2)
        self.assertCountEqual(results, [0, 1])
        task.refresh_from_db()
        self.assertEqual(task.status, OrderEmailStatus.RETRY)
        self.assertEqual(task.attempts, 1)
        self.assertEqual(task.last_attempt_at, self.now)
        self.assertEqual(task.next_attempt_at, recovery_time + timedelta(seconds=60))
        self.assertEqual(task.last_error, "EmailProcessingTimeoutError")
        self.assertEqual(task.processing_claim, "")
        self.assertIsNone(task.processing_started_at)
        self.assertIsNone(task.sent_at)
        self._assert_payments_unchanged()


@override_settings(
    ORDER_EMAIL_MAX_ATTEMPTS=7,
    ORDER_EMAIL_RETRY_DELAYS=(60, 300, 900, 3600, 21600, 86400),
    ORDER_EMAIL_PROCESSING_TIMEOUT=300,
    DEFAULT_FROM_EMAIL="shop@example.com",
)
class OrderEmailManagementCommandIssue34Tests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.counter = 0

    def _create_task(self, **overrides):
        self.counter += 1
        order = Order.objects.create(
            order_serial_number=f"ORD-TEST-CMD-{self.counter}",
            full_name="Test Customer", address="Test Address",
            phone="0888000000", user_email=f"customer{self.counter}@example.com",
            is_paid=True, paid_at=self.now,
            stripe_expected_amount=15000, stripe_expected_currency="eur",
        )
        fields = dict(order=order, recipient=order.user_email,
                      subject="Test confirmation", message="Test message",
                      status=OrderEmailStatus.PENDING, attempts=0,
                      next_attempt_at=self.now)
        fields.update(overrides)
        return OrderEmailOutbox.objects.create(**fields)

    def _run_command(self, recovered=0, processed=0, **options):
        output = StringIO()
        with patch("electry_art.orders.email_worker.timezone.now", return_value=self.now):
            call_command("process_order_emails", stdout=output, no_color=True, **options)
        self.assertEqual(output.getvalue().splitlines(), [
            f"Recovered stale tasks: {recovered}",
            f"Processed email tasks: {processed}",
        ])
        self.assertEqual(Order.objects.filter(
            is_paid=True, paid_at=self.now, stripe_expected_amount=15000,
            stripe_expected_currency="eur",
        ).count(), self.counter)

    def _assert_sent(self, task):
        task.refresh_from_db()
        self.assertEqual(task.status, OrderEmailStatus.SENT)
        self.assertEqual(task.attempts, 1)
        self.assertEqual(task.sent_at, self.now)
        self.assertIsNone(task.next_attempt_at)
        self.assertIsNone(task.processing_started_at)
        self.assertEqual(task.processing_claim, "")
        self.assertEqual(task.last_error, "")

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_empty_queue(self, smtp):
        self._run_command()
        smtp.assert_not_called()

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_single_task(self, smtp):
        task = self._create_task()
        self._run_command(processed=1)
        self._assert_sent(task)
        smtp.assert_called_once_with(subject=task.subject, message=task.message,
            from_email="shop@example.com", recipient_list=[task.recipient],
            fail_silently=False)

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_multiple_tasks(self, smtp):
        tasks = [self._create_task() for _ in range(3)]
        self._run_command(processed=3)
        self.assertEqual(smtp.call_count, 3)
        for task in tasks:
            self._assert_sent(task)
        self.assertCountEqual([c.kwargs["recipient_list"][0] for c in smtp.call_args_list],
                              [task.recipient for task in tasks])

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_explicit_limit(self, smtp):
        tasks = [self._create_task() for _ in range(3)]
        self._run_command(processed=2, limit=2)
        for task in tasks[:2]:
            self._assert_sent(task)
        tasks[2].refresh_from_db()
        self.assertEqual(tasks[2].status, OrderEmailStatus.PENDING)
        self.assertEqual(tasks[2].attempts, 0)
        self.assertEqual(smtp.call_count, 2)
        self._run_command(processed=1, limit=2)
        self._assert_sent(tasks[2])
        self.assertEqual(smtp.call_count, 3)

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_future_retry_is_skipped(self, smtp):
        due = self.now + timedelta(hours=1)
        task = self._create_task(status=OrderEmailStatus.RETRY, attempts=1,
            last_attempt_at=self.now, last_error="SMTPException", next_attempt_at=due)
        self._run_command()
        smtp.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.status, OrderEmailStatus.RETRY)
        self.assertEqual(task.attempts, 1)
        self.assertEqual(task.next_attempt_at, due)

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_recovers_stale_task_before_processing(self, smtp):
        old = self.now - timedelta(seconds=301)
        stale = self._create_task(status=OrderEmailStatus.PROCESSING, attempts=1,
            last_attempt_at=old, processing_started_at=old,
            processing_claim="a" * 32, next_attempt_at=None)
        pending = self._create_task()
        self._run_command(recovered=1, processed=1)
        stale.refresh_from_db()
        self.assertEqual(stale.status, OrderEmailStatus.RETRY)
        self.assertEqual(stale.attempts, 1)
        self.assertEqual(stale.next_attempt_at, self.now + timedelta(seconds=60))
        self.assertEqual(stale.last_error, "EmailProcessingTimeoutError")
        self.assertEqual(stale.processing_claim, "")
        self.assertIsNone(stale.processing_started_at)
        self._assert_sent(pending)
        smtp.assert_called_once()
        self.assertEqual(smtp.call_args.kwargs["recipient_list"], [pending.recipient])

    @patch("electry_art.orders.email_worker.send_mail")
    def test_smtp_failure_does_not_stop_queue(self, smtp):
        first = self._create_task()
        second = self._create_task()
        smtp.side_effect = [SMTPException("Simulated failure"), 1]
        self._run_command(processed=2)
        first.refresh_from_db()
        self.assertEqual(first.status, OrderEmailStatus.RETRY)
        self.assertEqual(first.attempts, 1)
        self.assertEqual(first.next_attempt_at, self.now + timedelta(seconds=60))
        self.assertEqual(first.last_error, "SMTPException")
        self.assertIsNone(first.sent_at)
        self.assertEqual(first.processing_claim, "")
        self._assert_sent(second)
        self.assertEqual(smtp.call_count, 2)

    @patch("electry_art.orders.email_worker.send_mail", return_value=1)
    def test_repeated_command_does_not_resend(self, smtp):
        task = self._create_task()
        self._run_command(processed=1)
        self._run_command()
        self._assert_sent(task)
        smtp.assert_called_once()

    @patch("electry_art.orders.management.commands.process_order_emails.process_next_email")
    @patch("electry_art.orders.management.commands.process_order_emails.recover_stale_emails")
    def test_invalid_limit(self, recover, process):
        for limit in (0, -1):
            with self.subTest(limit=limit), self.assertRaisesMessage(CommandError, "Limit must be a positive integer."):
                call_command("process_order_emails", limit=limit, stdout=StringIO())
        recover.assert_not_called()
        process.assert_not_called()

    @patch("electry_art.orders.management.commands.process_order_emails.process_next_email")
    @patch("electry_art.orders.management.commands.process_order_emails.recover_stale_emails")
    def test_invalid_worker_configuration(self, recover, process):
        cases = [dict(ORDER_EMAIL_MAX_ATTEMPTS=0),
                 dict(ORDER_EMAIL_RETRY_DELAYS=(60,)),
                 dict(ORDER_EMAIL_RETRY_DELAYS=(0, 300, 900, 3600, 21600, 86400)),
                 dict(ORDER_EMAIL_PROCESSING_TIMEOUT=0)]
        for overrides in cases:
            with self.subTest(overrides=overrides), self.settings(**overrides):
                with self.assertRaisesMessage(CommandError, "Invalid order email worker configuration."):
                    call_command("process_order_emails", stdout=StringIO())
        recover.assert_not_called()
        process.assert_not_called()

    @patch("electry_art.orders.management.commands.process_order_emails.process_next_email", return_value=True)
    @patch("electry_art.orders.management.commands.process_order_emails.recover_stale_emails", return_value=0)
    def test_default_limit_is_100(self, recover, process):
        self._run_command(processed=100)
        recover.assert_called_once_with()
        self.assertEqual(process.call_count, 100)


class OrderEmailManualIssue34Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = UserProfile.objects.create_superuser(username="manual34admin", email="admin34@example.com", password="TestPassword34!")
        cls.other = UserProfile.objects.create_superuser(username="manual34other", email="other34@example.com", password="TestPassword34!")
        cls.staff = UserProfile.objects.create_user(username="manual34staff", email="staff34@example.com", is_staff=True)
        cls.customer = UserProfile.objects.create_user(username="manual34customer", email="customer34@example.com")
        cls.inactive = UserProfile.objects.create_superuser(username="manual34inactive", email="inactive34@example.com", password="TestPassword34!", is_active=False)
        cls.tasks = {}
        for status in OrderEmailStatus.values:
            now = timezone.now()
            order = Order.objects.create(order_serial_number=f"MANUAL34-{status}", full_name="Test Customer", address="Gabrovo", phone="0888000000", user_email="buyer34@example.com", is_paid=True, paid_at=now, stripe_expected_amount=15000, stripe_expected_currency="eur")
            OrderItem.objects.create(order=order, product_name="Test product", quantity=1, price=Decimal("150.00"))
            cls.tasks[status] = OrderEmailOutbox.objects.create(order=order, recipient=order.user_email, subject="Original subject 34", message="Original message 34", status=status, attempts=7 if status == OrderEmailStatus.FAILED else 1, next_attempt_at=None, sent_at=now if status == OrderEmailStatus.SENT else None, last_error="SMTPException" if status == OrderEmailStatus.FAILED else "")

    def setUp(self):
        self.task = self.tasks[OrderEmailStatus.FAILED]
        self.list_url = reverse("failed_order_emails")
        self.detail_url = reverse("failed_order_email_detail", args=[self.task.pk])
        self.mark_url = reverse("mark_order_email_manually_sent", args=[self.task.pk])
        self.client.force_login(self.admin)

    def snapshot(self):
        return OrderEmailOutbox.objects.filter(pk=self.task.pk).values().get()

    def test_database_rejects_incomplete_manual_confirmation(self):
        for fields in ({"manually_sent_at": timezone.now()}, {"manually_sent_by": self.admin}):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                OrderEmailOutbox.objects.filter(pk=self.task.pk).update(**fields)

    def test_database_rejects_manual_confirmation_for_other_statuses(self):
        for status, task in self.tasks.items():
            if status != OrderEmailStatus.FAILED:
                with self.subTest(status=status), self.assertRaises(IntegrityError), transaction.atomic():
                    OrderEmailOutbox.objects.filter(pk=task.pk).update(manually_sent_at=timezone.now(), manually_sent_by=self.admin)

    def test_database_accepts_complete_failed_confirmation(self):
        OrderEmailOutbox.objects.filter(pk=self.task.pk).update(manually_sent_at=timezone.now(), manually_sent_by=self.admin)
        self.task.refresh_from_db()
        self.assertEqual(self.task.manually_sent_by_id, self.admin.pk)
        self.assertEqual(self.task.status, OrderEmailStatus.FAILED)

    def test_anonymous_access_denied(self):
        self.client.logout()
        before = self.snapshot()
        for method, url in ((self.client.get, self.list_url), (self.client.get, self.detail_url), (self.client.post, self.mark_url)):
            self.assertEqual(method(url).status_code, 302)
        self.assertEqual(self.snapshot(), before)

    def test_customer_and_staff_access_denied(self):
        before = self.snapshot()
        for user in (self.customer, self.staff):
            self.client.force_login(user)
            for method, url in ((self.client.get, self.list_url), (self.client.get, self.detail_url), (self.client.post, self.mark_url)):
                with self.subTest(user=user.pk, url=url):
                    self.assertEqual(method(url).status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_inactive_superuser_access_denied(self):
        self.client.force_login(self.inactive)
        before = self.snapshot()
        for method, url in ((self.client.get, self.list_url), (self.client.get, self.detail_url), (self.client.post, self.mark_url)):
            self.assertIn(method(url).status_code, (302, 403))
        self.assertEqual(self.snapshot(), before)

    def test_list_only_contains_unresolved_failed_tasks(self):
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([task.pk for task in response.context["email_tasks"]], [self.task.pk])
        self.assertContains(response, self.task.order.order_serial_number)
        self.assertIn("no-store", response["Cache-Control"])

    def test_detail_shows_original_email_readonly(self):
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        for value in (self.task.recipient, self.task.subject, self.task.message, self.mark_url):
            self.assertContains(response, value)
        self.assertContains(response, "readonly", count=3)
        self.assertIn("no-store", response["Cache-Control"])

    def test_other_statuses_cannot_be_viewed_or_confirmed(self):
        for status, task in self.tasks.items():
            if status == OrderEmailStatus.FAILED:
                continue
            before = OrderEmailOutbox.objects.filter(pk=task.pk).values().get()
            with self.subTest(status=status):
                self.assertEqual(self.client.get(reverse("failed_order_email_detail", args=[task.pk])).status_code, 404)
                self.assertEqual(self.client.post(reverse("mark_order_email_manually_sent", args=[task.pk])).status_code, 404)
                self.assertEqual(OrderEmailOutbox.objects.filter(pk=task.pk).values().get(), before)

    def test_get_cannot_confirm(self):
        before = self.snapshot()
        self.assertEqual(self.client.get(self.mark_url).status_code, 405)
        self.assertEqual(self.snapshot(), before)

    def test_csrf_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        before = self.snapshot()
        self.assertEqual(client.post(self.mark_url).status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_valid_csrf_confirmation(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.get(self.detail_url).status_code, 200)
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertRedirects(client.post(self.mark_url, {"csrfmiddlewaretoken": token}), self.list_url, fetch_redirect_response=False)
        self.task.refresh_from_db()
        self.assertEqual(self.task.manually_sent_by_id, self.admin.pk)

    def test_confirmation_preserves_all_original_data_and_does_not_send(self):
        before = self.snapshot()
        order_before = Order.objects.filter(pk=self.task.order_id).values().get()
        items_before = list(OrderItem.objects.filter(order_id=self.task.order_id).values())
        with patch("electry_art.orders.views.audit_event") as audit, patch("django.core.mail.backends.smtp.EmailBackend.send_messages") as smtp, patch("electry_art.orders.email_worker.send_mail") as worker_send:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(self.mark_url, {"status": OrderEmailStatus.SENT, "attempts": 0, "recipient": "changed@example.com", "subject": "Changed", "message": "Changed", "manually_sent_by": self.other.pk})
            self.assertRedirects(response, self.list_url, fetch_redirect_response=False)
            smtp.assert_not_called()
            worker_send.assert_not_called()
            audit.assert_called_once()
            self.assertEqual(audit.call_args.args[0], "ORDER_EMAIL_MANUALLY_SENT")
            self.assertEqual(audit.call_args.kwargs["actor"].id, self.admin.pk)
            self.assertEqual(audit.call_args.kwargs["order_id"], self.task.order_id)
        after = self.snapshot()
        self.assertIsNotNone(after.pop("manually_sent_at"))
        self.assertEqual(after.pop("manually_sent_by_id"), self.admin.pk)
        before.pop("manually_sent_at")
        before.pop("manually_sent_by_id")
        self.assertEqual(after, before)
        self.assertEqual(Order.objects.filter(pk=self.task.order_id).values().get(), order_before)
        self.assertEqual(list(OrderItem.objects.filter(order_id=self.task.order_id).values()), items_before)

    def test_repeat_confirmation_preserves_first_actor_and_time(self):
        self.client.post(self.mark_url)
        before = self.snapshot()
        self.client.force_login(self.other)
        with patch("electry_art.orders.views.audit_event") as audit:
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.post(self.mark_url).status_code, 302)
            audit.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_confirmed_task_disappears_from_list_but_detail_remains(self):
        self.client.post(self.mark_url)
        self.assertEqual(list(self.client.get(self.list_url).context["email_tasks"]), [])
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.mark_url)
        self.assertContains(response, self.admin.username)

    def test_worker_does_not_reprocess_manually_confirmed_task(self):
        self.client.post(self.mark_url)
        before = self.snapshot()
        with patch("electry_art.orders.email_worker.send_mail") as send:
            self.assertFalse(process_next_email())
            send.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_outbox_registered_in_django_admin_for_diagnostics(self):
        from django.contrib import admin
        self.assertTrue(admin.site.is_registered(OrderEmailOutbox))
        self.assertIsNone(admin.site._registry[OrderEmailOutbox].actions)


class OrderEmailManualConcurrencyIssue34Tests(TransactionTestCase):
    def test_two_superusers_confirm_only_once(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from django.db import connection, close_old_connections
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row-level locking is required")
        users = [UserProfile.objects.create_superuser(username=f"manual34race{i}", email=f"race{i}@example.com", password="TestPassword34!") for i in range(2)]
        order = Order.objects.create(order_serial_number="MANUAL34-RACE", full_name="Customer", address="Gabrovo", phone="0888000000", is_paid=True)
        task = OrderEmailOutbox.objects.create(order=order, recipient="buyer@example.com", subject="Subject", message="Message", status=OrderEmailStatus.FAILED, attempts=7, next_attempt_at=None)
        url = reverse("mark_order_email_manually_sent", args=[task.pk])
        barrier = threading.Barrier(2)
        def submit(user):
            close_old_connections()
            try:
                client = Client()
                client.force_login(user)
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                barrier.wait(timeout=10)
                return client.post(url).status_code
            finally:
                connection.close()
        with patch("electry_art.orders.views.audit_event") as audit:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(submit, user) for user in users]
                self.assertEqual([f.result(timeout=20) for f in futures], [302, 302])
            audit.assert_called_once()
        task.refresh_from_db()
        self.assertIsNotNone(task.manually_sent_at)
        self.assertIn(task.manually_sent_by_id, [user.pk for user in users])
        self.assertEqual(task.manually_sent_by_id, audit.call_args.kwargs["actor"].id)
        self.assertEqual(task.status, OrderEmailStatus.FAILED)
        self.assertEqual(task.attempts, 7)


class SiteBaseURLIssue35ATests(SimpleTestCase):
    def test_development_origins(self):
        from electry_art.core.site_url import validate_site_base_url
        for url in ("http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000"):
            with self.subTest(url=url):
                self.assertEqual(validate_site_base_url(url, debug=True), url)

    def test_production_origin(self):
        from electry_art.core.site_url import validate_site_base_url
        self.assertEqual(validate_site_base_url("https://example.com/", debug=False), "https://example.com")

    def test_missing_and_malformed_origins(self):
        from django.core.exceptions import ImproperlyConfigured
        from electry_art.core.site_url import validate_site_base_url
        for debug in (True, False):
            for url in (None, "", "example.com", "ftp://example.com", "https://user@example.com", "https://example.com/path", "https://example.com?", "https://example.com#", "https://example.com:99999", "https://example.com:0", "https://exa mple.com", "https://example.com\\evil", "https://[::1", "https://example.com:"):
                with self.subTest(url=url, debug=debug), self.assertRaises(ImproperlyConfigured):
                    validate_site_base_url(url, debug=debug)

    def test_production_rejects_http_and_local_origins(self):
        from django.core.exceptions import ImproperlyConfigured
        from electry_art.core.site_url import validate_site_base_url
        for url in ("http://example.com", "https://localhost", "https://127.0.0.1", "https://192.168.1.1", "https://[::1]", "https://shop.local", "https://shop.internal", "https://shop.test", "https://2130706433", "https://127.1"):
            with self.subTest(url=url), self.assertRaises(ImproperlyConfigured):
                validate_site_base_url(url, debug=False)


@override_settings(SITE_BASE_URL="https://example.com", STRIPE_SECRET_KEY="sk_test_example")
class OrderLanguageIssue35CTests(TestCase):
    def setUp(self):
        self.product = Product.objects.create(
            name="Language test", serial_number="LANG-35C",
            name_en="Language test",
            name_bg="Езиков тест",
            product_image="test_images/product.jpg",
            type=ProductType.objects.create(name="Language type"),
            material=ProductMaterial.objects.create(name="Language material"),
            color=ProductColor.objects.create(name="Language color"),
            size="10x10", weight="0.250", price=Decimal("12.50"),
            is_available=True,
        )

    def _checkout(self, language, registered):
        from django.utils import translation
        client = Client()
        if registered:
            user = UserProfile.objects.create_user(
                username="buyer_" + language, email=language + "@example.com",
                password="test-password",
            )
            address = Address.objects.create(user=user, country="Bulgaria",
                town="Gabrovo", address="Test street", phone_num="0888000000")
            CartItem.objects.create(cart=Cart.objects.create(user=user),
                product=self.product, quantity=2)
            client.force_login(user)
            name, payload = "checkout", {"delivery_address": str(address.pk)}
        else:
            session = client.session
            session["cart"] = {str(self.product.pk): 2}
            session.save()
            name, payload = "guest_checkout", {"full_name": "Test Customer",
                "phone": "0888000000", "email": language + "@example.com",
                "address": "Test street, Gabrovo"}
        with translation.override(language):
            url = reverse(name)
        with patch("electry_art.orders.views.stripe.checkout.Session.create") as create:
            create.return_value = SimpleNamespace(id="cs_" + language, url="https://checkout.stripe.com/test")
            self.assertEqual(client.post(url, payload).status_code, 302)
            order = Order.objects.get(user_email=language + "@example.com")
            self.assertEqual(order.language, language)
            with translation.override("en" if language == "bg" else "bg"):
                self.assertEqual(client.post(reverse(name), payload).status_code, 302)
            order.refresh_from_db()
            self.assertEqual(order.language, language)
            self.assertEqual(create.call_count, 1)
        return order

    def _confirmation(self, language, registered):
        from django.utils import translation
        order = self._checkout(language, registered)
        order.is_paid = True
        order.save(update_fields=["is_paid"])
        other = "en" if language == "bg" else "bg"
        with translation.override(other), transaction.atomic():
            task, created = enqueue_order_confirmation(order)
            self.assertEqual(translation.get_language(), other)
        self.assertTrue(created)
        self.assertIn("25.00 EUR", task.message)
        self.assertIn(order.order_serial_number, task.subject)
        self.assertIn("Потвърждение на поръчка" if language == "bg" else "Order confirmation", task.subject)
        self.assertIn("Вашата поръчка" if language == "bg" else "Your order", task.message)
        if registered:
            self.assertIn(f"https://example.com/{language}/orders/details/{order.pk}/", task.message)
        else:
            self.assertNotIn("https://", task.message)
        with translation.override(other), transaction.atomic():
            repeated, created = enqueue_order_confirmation(order)
        self.assertFalse(created)
        self.assertEqual(repeated.message, task.message)
        self.assertEqual(repeated.subject, task.subject)

    def test_registered_bg(self):
        self._confirmation("bg", True)

    def test_registered_en(self):
        self._confirmation("en", True)

    def test_guest_bg(self):
        self._confirmation("bg", False)

    def test_guest_en(self):
        self._confirmation("en", False)

    def test_default_language(self):
        self.assertEqual(Order().language, "en")

    def test_invalid_language_rejected_by_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Order.objects.create(order_serial_number="INVALID-LANG", full_name="Test",
                address="Test", phone="0888000000", language="de")

    def test_missing_or_unsupported_request_language(self):
        from .views import checkout_language
        for request in (SimpleNamespace(), SimpleNamespace(LANGUAGE_CODE="de")):
            self.assertEqual(checkout_language(request), "en")

@override_settings(STRIPE_WEBHOOK_SECRET="test_webhook_secret", STRIPE_SECRET_KEY="sk_test_example")
class StripePaymentSuccessIssue36Tests(TestCase):
    """Receipt rendering, browser ownership and read-only payment confirmation."""

    def setUp(self):
        self.owner = UserProfile.objects.create_user(username="owner36", email="owner36@example.com", password="test-password")
        self.other = UserProfile.objects.create_user(username="other36", email="other36@example.com", password="test-password")
        self.product = Product.objects.create(
            name="Receipt product", name_en="Receipt product", name_bg="Тестов продукт",
            serial_number="RECEIPT-36", product_image="test_images/product.jpg",
            type=ProductType.objects.create(name="Receipt type"),
            material=ProductMaterial.objects.create(name="Receipt material"),
            color=ProductColor.objects.create(name="Receipt color"),
            size="10x10", weight="0.250", price=Decimal("2.50"), is_available=True,
        )
        self.order = Order.objects.create(
            user=self.owner, order_serial_number="ORD-RECEIPT-36", full_name="Receipt Customer",
            address="Test address", phone="0888000000", user_email=self.owner.email,
            payment_provider="stripe", stripe_checkout_session_id="cs_receipt_36",
            stripe_expected_amount=500, stripe_expected_currency="eur", language="bg",
        )
        OrderItem.objects.create(order=self.order, product=self.product,
                                 product_name=self.product.name, quantity=2, price=Decimal("2.50"))
        self.client.force_login(self.owner)
        self.retrieve = self.enterContext(patch("electry_art.orders.views.stripe.checkout.Session.retrieve"))
        self.retrieve.return_value = SimpleNamespace(client_reference_id=str(self.order.pk), payment_status="paid")

    def _url(self, name, language="en", **kwargs):
        from django.utils import translation
        with translation.override(language):
            return reverse(name, kwargs=kwargs or None)

    def _get(self, client=None, language="en", session_id="cs_receipt_36"):
        return (client if client is not None else self.client).get(
            self._url("stripe_payment_success", language), {"session_id": session_id})

    def _paid(self):
        self.order.is_paid = True
        self.order.paid_at = timezone.now()
        self.order.save(update_fields=["is_paid", "paid_at"])

    def _guest(self, quantity=2):
        from electry_art.cart.utils import SessionCart
        client = Client()
        session = client.session
        session[SessionCart.GUEST_ID_KEY] = "guest-receipt-36"
        session[SessionCart.SESSION_KEY] = {str(self.product.pk): quantity}
        session.save()
        self.order.user = None
        self.order.guest_cart_id = "guest-receipt-36"
        self.order.save(update_fields=["user", "guest_cart_id"])
        return client

    def _snapshot(self):
        return (Order.objects.filter(pk=self.order.pk).values().get(),
                list(self.order.items.order_by("pk").values()),
                list(OrderEmailOutbox.objects.filter(order=self.order).order_by("pk").values()))

    def _redirect_cart(self, response, language="en"):
        self.assertRedirects(response, self._url("cart_view", language), fetch_redirect_response=False)
        self.assertNotContains(response, self.order.order_serial_number, status_code=302)

    def _receipt(self, response, language, registered, paid):
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "orders/stripe_payment_success.html")
        self.assertEqual(response.context["payment_confirmed"], paid)
        self.assertEqual(response.context["can_view_order"], registered and paid)
        self.assertContains(response, self.order.order_serial_number)
        self.assertContains(response, self._url("index", language))
        detail = self._url("order_detail", language, pk=self.order.pk)
        if paid:
            self.assertEqual(response.context["paid_amount"], Decimal("5.00"))
            self.assertEqual(response.context["paid_currency"], "EUR")
            self.assertContains(response, "Успешно плащане!" if language == "bg" else "Payment successful")
            self.assertContains(response, "5,00 EUR" if language == "bg" else "5.00 EUR")
        else:
            self.assertIsNone(response.context["paid_amount"])
            self.assertContains(response, "Плащането се обработва" if language == "bg" else "Payment is being processed")
            self.assertNotContains(response, 'class="payment-result__amount"')
            self.assertNotContains(response, 'class="payment-result__notice"')
        if registered and paid:
            self.assertContains(response, f'href="{detail}"')
        else:
            self.assertNotContains(response, f'href="{detail}"')

    def test_registered_paid_en(self):
        self._paid()
        self._receipt(self._get(), "en", True, True)

    def test_registered_paid_bg(self):
        self._paid()
        self._receipt(self._get(language="bg"), "bg", True, True)

    def test_guest_paid_en(self):
        client = self._guest()
        self._paid()
        self._receipt(self._get(client), "en", False, True)

    def test_guest_paid_bg(self):
        client = self._guest()
        self._paid()
        self._receipt(self._get(client, "bg"), "bg", False, True)

    def test_registered_pending_both_languages_no_mutation(self):
        cart = Cart.objects.create(user=self.owner)
        item = CartItem.objects.create(cart=cart, product=self.product, quantity=2)
        before = self._snapshot()
        for language in ("en", "bg"):
            with self.subTest(language=language):
                self._receipt(self._get(language=language), language, True, False)
        self.assertEqual(self._snapshot(), before)
        item.refresh_from_db()
        self.assertEqual(item.quantity, 2)

    def test_guest_pending_both_languages_no_deduction(self):
        from electry_art.cart.utils import SessionCart
        client = self._guest()
        before = self._snapshot()
        for language in ("en", "bg"):
            self._receipt(self._get(client, language), language, False, False)
        self.assertEqual(client.session[SessionCart.SESSION_KEY], {str(self.product.pk): 2})
        self.assertNotIn(str(self.order.pk), client.session.get(SessionCart.RECONCILED_KEY, []))
        self.assertEqual(self._snapshot(), before)

    def test_database_confirmation_authoritative_even_if_stripe_reports_unpaid(self):
        self._paid()
        self.retrieve.return_value.payment_status = "unpaid"
        self._receipt(self._get(), "en", True, True)

    def test_missing_session_id(self):
        self._redirect_cart(self.client.get(self._url("stripe_payment_success")))
        self.retrieve.assert_not_called()

    def test_empty_session_id(self):
        self._redirect_cart(self._get(session_id=""))
        self.retrieve.assert_not_called()

    def test_missing_order_reference(self):
        self.retrieve.return_value.client_reference_id = None
        self._redirect_cart(self._get())

    def test_unknown_order_reference(self):
        self.retrieve.return_value.client_reference_id = str(self.order.pk + 100000)
        self.assertEqual(self._get().status_code, 404)

    def test_mismatched_stored_session(self):
        self._redirect_cart(self._get(session_id="cs_wrong_36"))

    def test_stripe_retrieval_error(self):
        import stripe
        self.retrieve.side_effect = stripe.error.APIConnectionError("Test failure")
        self._redirect_cart(self._get())

    def test_anonymous_cannot_view_registered_receipt(self):
        self._paid()
        self._redirect_cart(self._get(Client()))

    def test_other_user_cannot_view_registered_receipt_or_details(self):
        self._paid()
        client = Client()
        client.force_login(self.other)
        self._redirect_cart(self._get(client))
        self.assertEqual(client.get(self._url("order_detail", pk=self.order.pk)).status_code, 404)

    def test_guest_receipt_rejects_other_browser(self):
        self._guest()
        self._paid()
        self._redirect_cart(self._get(Client()))

    def test_guest_receipt_rejects_different_guest_id(self):
        from electry_art.cart.utils import SessionCart
        self._guest()
        self._paid()
        client = Client()
        session = client.session
        session[SessionCart.GUEST_ID_KEY] = "different-guest-36"
        session[SessionCart.SESSION_KEY] = {str(self.product.pk): 5}
        session.save()
        self._redirect_cart(self._get(client))
        self.assertEqual(client.session[SessionCart.SESSION_KEY], {str(self.product.pk): 5})

    def test_authenticated_user_cannot_view_guest_receipt(self):
        self._guest()
        self._paid()
        self._redirect_cart(self._get())

    def test_guest_refresh_preserves_new_quantities(self):
        from electry_art.cart.utils import SessionCart
        client = self._guest(quantity=5)
        self._paid()
        before = self._snapshot()
        self._receipt(self._get(client), "en", False, True)
        session = client.session
        self.assertEqual(session[SessionCart.SESSION_KEY], {str(self.product.pk): 3})
        self.assertIn(str(self.order.pk), session[SessionCart.RECONCILED_KEY])
        session[SessionCart.SESSION_KEY] = {str(self.product.pk): 7}
        session.save()
        for language in ("bg", "en"):
            self._receipt(self._get(client, language), language, False, True)
            self.assertEqual(client.session[SessionCart.SESSION_KEY], {str(self.product.pk): 7})
            self.assertEqual(client.session[SessionCart.RECONCILED_KEY].count(str(self.order.pk)), 1)
        self.assertEqual(self._snapshot(), before)

    def test_registered_refresh_preserves_cart_and_order(self):
        self._paid()
        cart = Cart.objects.create(user=self.owner)
        item = CartItem.objects.create(cart=cart, product=self.product, quantity=3)
        enqueue_order_confirmation(self.order)
        before = self._snapshot()
        for language in ("en", "bg"):
            self._receipt(self._get(language=language), language, True, True)
        item.refresh_from_db()
        self.assertEqual(item.quantity, 3)
        self.assertEqual(self._snapshot(), before)

    def test_delayed_webhook_then_refresh_and_duplicate_event(self):
        cart = Cart.objects.create(user=self.owner)
        item = CartItem.objects.create(cart=cart, product=self.product, quantity=5)
        self._receipt(self._get(), "en", True, False)
        event = {"id": "evt_receipt_36", "type": "checkout.session.completed", "data": {"object": {
            "id": self.order.stripe_checkout_session_id, "payment_intent": "pi_receipt_36",
            "payment_status": "paid", "amount_total": 500, "currency": "eur", "mode": "payment",
            "livemode": False, "client_reference_id": str(self.order.pk),
            "metadata": {"order_id": str(self.order.pk), "order_serial_number": self.order.order_serial_number},
        }}}
        with patch("electry_art.orders.views.stripe.Webhook.construct_event", return_value=event):
            def webhook():
                return self.client.post(reverse("stripe_webhook"), data=b"{}", content_type="application/json", HTTP_STRIPE_SIGNATURE="test_signature")
            self.assertEqual(webhook().status_code, 200)
            self.order.refresh_from_db()
            self.assertTrue(self.order.is_paid)
            self.assertIsNotNone(self.order.paid_at)
            self.assertEqual(self.order.stripe_payment_intent_id, "pi_receipt_36")
            task = OrderEmailOutbox.objects.get(order=self.order)
            self.assertEqual(task.status, OrderEmailStatus.PENDING)
            self.assertEqual(task.attempts, 0)
            self.assertIn("Потвърждение на поръчка", task.subject)
            before = self._snapshot()
            self._receipt(self._get(language="bg"), "bg", True, True)
            self.assertEqual(webhook().status_code, 200)
            self._receipt(self._get(), "en", True, True)
        self.assertEqual(self._snapshot(), before)
        item.refresh_from_db()
        self.assertEqual(item.quantity, 3)

    def test_receipt_not_cacheable(self):
        self._paid()
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertIn("private", response.headers["Cache-Control"])


class OrderEditAuditIssue39Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = UserProfile.objects.create_user(
            username="audit_staff_39", email="staff39@example.com",
            password="test-password", is_staff=True,
        )
        cls.order = Order.objects.create(
            order_serial_number="ORD-AUDIT-39", full_name="Original Customer",
            user_email="original39@example.com", phone="0888111111",
            address="Original Street 39", is_paid=True, paid_at=timezone.now(),
        )

    def setUp(self):
        self.client.force_login(self.staff)
        self.url = reverse("order_edit", kwargs={"pk": self.order.pk})

    def _post(self, **changes):
        data = {field: getattr(self.order, field) for field in
                ("full_name", "user_email", "phone", "address")}
        data.update(changes)
        return self.client.post(self.url, data)

    def _events(self, **changes):
        with self.assertLogs("electryart.orders", level="INFO") as app:
            with self.assertLogs("electryart.audit", level="INFO") as audit:
                with self.captureOnCommitCallbacks(execute=True):
                    response = self._post(**changes)
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        return [r.getMessage() for r in app.records], [r.getMessage() for r in audit.records]

    def _assert_events(self, logs, status=None, fields=None):
        import re
        for index, messages in enumerate(logs):
            events = [m for m in messages if "ORDER_STATUS_CHANGED" in m or "ORDER_DETAILS_CHANGED" in m]
            self.assertEqual(len(events), int(status is not None) + int(fields is not None))
            for message in events:
                self.assertIn(f"order_id={self.order.pk}", message)
                self.assertIn(f"serial={self.order.order_serial_number}", message)
                self.assertRegex(message, r"request_id=[0-9a-f]{32}\b")
                self.assertIn(f"{'staff_id' if index == 0 else 'actor_id'}={self.staff.pk}", message)
                if index == 1:
                    self.assertIn("actor_type=staff", message)
                if "ORDER_STATUS_CHANGED" in message:
                    before, after = status
                    self.assertIn(f"{'from' if index == 0 else 'status_from'}={before}", message)
                    self.assertIn(f"{'to' if index == 0 else 'status_to'}={after}", message)
                else:
                    self.assertEqual(re.search(r"changed_fields=(\S+)", message).group(1), fields)

    def test_acceptance(self):
        self._assert_events(self._events(is_accepted="on"), status=("accepted=False,sent=False", "accepted=True,sent=False"))
        self.assertTrue(self.order.is_accepted)
        self.assertFalse(self.order.is_sent)

    def test_shipping(self):
        Order.objects.filter(pk=self.order.pk).update(is_accepted=True)
        self._assert_events(self._events(is_accepted="on", is_sent="on"), status=("accepted=True,sent=False", "accepted=True,sent=True"))
        self.assertTrue(self.order.is_sent)

    def test_shipping_automatically_accepts(self):
        self._assert_events(self._events(is_sent="on"), status=("accepted=False,sent=False", "accepted=True,sent=True"))
        self.assertTrue(self.order.is_accepted)
        self.assertTrue(self.order.is_sent)

    def test_single_contact_field(self):
        self._assert_events(self._events(phone="0888222222"), fields="phone")
        self.assertEqual(self.order.phone, "0888222222")

    def test_multiple_contact_fields(self):
        self._assert_events(self._events(phone="0888222222", address="Updated Street 39"), fields="phone,address")
        self.assertEqual(self.order.address, "Updated Street 39")
        self.assertEqual(self.order.phone, "0888222222")

    def test_status_and_details(self):
        self._assert_events(self._events(is_accepted="on", address="Updated Street 39"), status=("accepted=False,sent=False", "accepted=True,sent=False"), fields="address")
        self.assertTrue(self.order.is_accepted)
        self.assertEqual(self.order.address, "Updated Street 39")

    def test_no_contact_values_in_logs(self):
        changes = dict(full_name="Updated Customer", user_email="updated39@example.com", phone="0888222222", address="Updated Street 39")
        old = [getattr(self.order, field) for field in changes]
        logs = self._events(**changes)
        self._assert_events(logs, fields="full_name,user_email,phone,address")
        for messages in logs:
            for value in old + list(changes.values()):
                self.assertNotIn(value, "\n".join(messages))
        for field, value in changes.items():
            self.assertEqual(getattr(self.order, field), value)

    def _assert_no_edit_events(self, app, audit):
        for logger in (app, audit):
            for call in logger.call_args_list:
                self.assertNotIn("ORDER_STATUS_CHANGED", str(call))
                self.assertNotIn("ORDER_DETAILS_CHANGED", str(call))

    def test_no_changes(self):
        with patch("electry_art.orders.views.log.info") as app, patch("electry_art.core.audit.audit_logger.info") as audit:
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self._post().status_code, 302)
            self._assert_no_edit_events(app, audit)

    def test_unpaid_rejection(self):
        Order.objects.filter(pk=self.order.pk).update(is_paid=False, paid_at=None)
        with patch("electry_art.orders.views.log.info") as app, patch("electry_art.core.audit.audit_logger.info") as audit:
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self._post(is_sent="on", phone="0888222222").status_code, 200)
            self._assert_no_edit_events(app, audit)
        self.order.refresh_from_db()
        self.assertFalse(self.order.is_accepted)
        self.assertFalse(self.order.is_sent)
        self.assertEqual(self.order.phone, "0888111111")

    def test_events_deferred_until_commit_callback(self):
        with patch("electry_art.orders.views.log.info") as app, patch("electry_art.core.audit.audit_logger.info") as audit:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                self.assertEqual(self._post(is_accepted="on", phone="0888222222").status_code, 302)
                self._assert_no_edit_events(app, audit)
            self.assertTrue(callbacks)
            for callback in callbacks:
                callback()
            self.assertEqual(sum("ORDER_STATUS_CHANGED" in str(c) for c in app.call_args_list), 1)
            self.assertEqual(sum("ORDER_DETAILS_CHANGED" in str(c) for c in audit.call_args_list), 1)

    def test_rollback_discards_events(self):
        with patch("electry_art.orders.views.log.info") as app, patch("electry_art.core.audit.audit_logger.info") as audit:
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(RuntimeError):
                    with transaction.atomic():
                        self.assertEqual(self._post(is_accepted="on", phone="0888222222").status_code, 302)
                        self.assertTrue(Order.objects.get(pk=self.order.pk).is_accepted)
                        raise RuntimeError("Simulated rollback")
            self._assert_no_edit_events(app, audit)
        self.order.refresh_from_db()
        self.assertFalse(self.order.is_accepted)
        self.assertEqual(self.order.phone, "0888111111")

    def test_old_state_comes_from_locked_row(self):
        from .views import OrdersEditView
        original = OrdersEditView.form_valid

        def changed_before_lock(view, form):
            Order.objects.filter(pk=self.order.pk).update(is_accepted=True, phone="0888333333")
            return original(view, form)

        with patch.object(OrdersEditView, "form_valid", changed_before_lock):
            logs = self._events(is_sent="on")
        self._assert_events(logs, status=("accepted=True,sent=False", "accepted=True,sent=True"), fields="phone")
        self.assertEqual(self.order.phone, "0888111111")
