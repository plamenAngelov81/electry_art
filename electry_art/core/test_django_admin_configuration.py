"""Regression tests for the Django Admin model configuration."""

from decimal import Decimal

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils.translation import override

from electry_art.cart.models import Cart, CartItem
from electry_art.orders.models import Order, OrderEmailOutbox, OrderEmailStatus, OrderItem
from electry_art.products.models import Like, Product, ProductColor, ProductMaterial, ProductPhoto, ProductType
from electry_art.site_support.models import Inquiry
from electry_art.user_profiles.models import Address, UserProfile


class DjangoAdminConfigurationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.developer = user_model.objects.create_superuser(
            username="admin_config_developer", email="admin-config@example.com",
            password="AdminConfigTest42!",
        )
        cls.customer = user_model.objects.create_user(
            username="admin_config_customer", email="admin-customer@example.com",
            password="AdminConfigTest42!",
        )
        cls.staff = user_model.objects.create_user(
            username="admin_config_staff", email="admin-staff@example.com",
            password="AdminConfigTest42!", is_staff=True,
        )
        cls.product_type = ProductType.objects.create(name="Admin test type", name_en="Admin test type", name_bg="Тестов тип")
        cls.material = ProductMaterial.objects.create(name="Admin test material", name_en="Admin test material", name_bg="Тестов материал")
        cls.color = ProductColor.objects.create(name="Admin test color", name_en="Admin test color", name_bg="Тестов цвят")
        cls.product = Product.objects.create(
            serial_number="ADMIN-CONFIG-42", name="Admin test product", name_en="Admin test product", name_bg="Тестов продукт",
            description_en="Test description", description_bg="Тестово описание",
            type=cls.product_type, material=cls.material, color=cls.color,
            size="10x10", weight=Decimal("0.250"), price=Decimal("5.00"),
            product_image="tests/admin-product.jpg",
        )
        cls.photo = ProductPhoto.objects.create(
            product=cls.product, photo_name="Admin test photo", product_image="tests/admin-photo.jpg",
        )
        cls.like = Like.objects.create(user=cls.customer, product=cls.product)
        cls.address = Address.objects.create(
            user=cls.customer, country="Bulgaria", town="Gabrovo", address="Admin test street",
            phone_num="0888000000", is_default=True,
        )
        cls.cart = Cart.objects.create(user=cls.customer)
        cls.cart_item = CartItem.objects.create(cart=cls.cart, product=cls.product, quantity=2)
        cls.order = Order.objects.create(
            user=cls.customer, order_serial_number="ADMIN-ORDER-42", full_name="Test customer",
            address="Admin test street", phone="0888000000", user_email=cls.customer.email,
            stripe_checkout_session_id="cs_admin_test", stripe_expected_amount=1000,
        )
        cls.order_item = OrderItem.objects.create(
            order=cls.order, product=cls.product, product_name="Admin test product",
            quantity=2, price=Decimal("5.00"),
        )
        cls.outbox = OrderEmailOutbox.objects.create(
            order=cls.order, recipient=cls.customer.email, subject="Test order email",
            message="Original email message", status=OrderEmailStatus.FAILED,
            attempts=7, next_attempt_at=None,
        )
        cls.inquiry = Inquiry.objects.create(email=cls.customer.email, message="Original inquiry")
        cls.staff.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="orders", content_type__model="orderemailoutbox",
        ))

    def setUp(self):
        self.client.force_login(self.developer)

    def records(self):
        return (
            self.product_type, self.material, self.color, self.product, self.photo, self.like,
            self.cart, self.cart_item, self.order, self.order_item, self.outbox,
            self.inquiry, self.customer, self.address,
        )

    def url(self, model, action, pk=None):
        with override("en"):
            name = f"admin:{model._meta.app_label}_{model._meta.model_name}_{action}"
            return reverse(name, args=[pk] if pk is not None else None)

    def test_all_fourteen_models_registered(self):
        for record in self.records():
            with self.subTest(model=type(record).__name__):
                self.assertTrue(admin.site.is_registered(type(record)))

    def test_all_changelists_render_and_show_records(self):
        for record in self.records():
            model = type(record)
            with self.subTest(model=model.__name__):
                response = self.client.get(self.url(model, "changelist"), secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn(record.pk, [obj.pk for obj in response.context["cl"].result_list])

    def test_all_change_or_view_pages_render(self):
        for record in self.records():
            model = type(record)
            with self.subTest(model=model.__name__):
                response = self.client.get(self.url(model, "change", record.pk), secure=True)
                self.assertEqual(response.status_code, 200)

    def test_editable_models_add_pages_render(self):
        for record in self.records():
            model = type(record)
            if model in (OrderEmailOutbox, Inquiry):
                continue
            with self.subTest(model=model.__name__):
                response = self.client.get(self.url(model, "add"), secure=True)
                self.assertEqual(response.status_code, 200)

    def test_search_across_related_models_and_translations(self):
        searches = (
            (ProductType, "Тестов тип", self.product_type),
            (ProductMaterial, "Admin test material", self.material),
            (ProductColor, "Тестов цвят", self.color),
            (Product, "ADMIN-CONFIG-42", self.product),
            (ProductPhoto, "ADMIN-CONFIG-42", self.photo),
            (Like, self.customer.email, self.like),
            (Cart, self.customer.email, self.cart),
            (CartItem, "Тестов продукт", self.cart_item),
            (Order, "ADMIN-ORDER-42", self.order),
            (OrderItem, "ADMIN-ORDER-42", self.order_item),
            (OrderEmailOutbox, "ADMIN-ORDER-42", self.outbox),
            (Inquiry, self.customer.email, self.inquiry),
            (UserProfile, self.customer.email, self.customer),
            (Address, self.customer.email, self.address),
        )
        for model, query, record in searches:
            with self.subTest(model=model.__name__, query=query):
                url = self.url(model, "changelist")
                response = self.client.get(url, {"q": query}, secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn(record.pk, [obj.pk for obj in response.context["cl"].result_list])
                no_match = self.client.get(url, {"q": "nonexistent-admin-record-42"}, secure=True)
                self.assertEqual(no_match.status_code, 200)
                self.assertEqual(list(no_match.context["cl"].result_list), [])

    def test_filters_by_product_availability_order_payment_and_email_status(self):
        filters = (
            (Product, "is_available__exact", "1", "0", self.product),
            (Order, "is_paid__exact", "0", "1", self.order),
            (OrderEmailOutbox, "status__exact", OrderEmailStatus.FAILED, OrderEmailStatus.SENT, self.outbox),
        )
        for model, field, matching, nonmatching, record in filters:
            with self.subTest(model=model.__name__):
                url = self.url(model, "changelist")
                response = self.client.get(url, {field: matching}, secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn(record.pk, [obj.pk for obj in response.context["cl"].result_list])
                response = self.client.get(url, {field: nonmatching}, secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.context["cl"].result_list), [])

    def test_system_managed_payment_fields_are_read_only(self):
        response = self.client.get(self.url(Order, "change", self.order.pk), secure=True)
        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        for field in (
            "is_paid", "paid_at", "payment_provider", "stripe_checkout_session_id",
            "stripe_payment_intent_id", "stripe_expected_amount", "stripe_expected_currency",
            "checkout_attempt_key", "checkout_processing_claim", "checkout_cart_fingerprint",
        ):
            with self.subTest(field=field):
                self.assertNotIn(field, form.fields)
                self.assertIn(field, admin.site._registry[Order].readonly_fields)

    def test_outbox_all_fields_read_only_and_no_bulk_actions(self):
        model_admin = admin.site._registry[OrderEmailOutbox]
        self.assertEqual(set(model_admin.readonly_fields), {
            field.name for field in OrderEmailOutbox._meta.concrete_fields
        })
        self.assertIsNone(model_admin.actions)
        response = self.client.get(self.url(OrderEmailOutbox, "change", self.outbox.pk), secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.outbox.message)
        self.assertEqual(list(response.context["adminform"].form.fields), [])

    def test_outbox_rejects_add_change_delete_and_bulk_delete(self):
        before = OrderEmailOutbox.objects.filter(pk=self.outbox.pk).values().get()
        self.assertEqual(self.client.get(self.url(OrderEmailOutbox, "add"), secure=True).status_code, 403)
        self.assertEqual(self.client.post(
            self.url(OrderEmailOutbox, "change", self.outbox.pk),
            {"status": OrderEmailStatus.SENT, "attempts": 0}, secure=True,
        ).status_code, 403)
        delete_url = self.url(OrderEmailOutbox, "delete", self.outbox.pk)
        self.assertEqual(self.client.get(delete_url, secure=True).status_code, 403)
        self.assertEqual(self.client.post(delete_url, {"post": "yes"}, secure=True).status_code, 403)
        self.client.post(self.url(OrderEmailOutbox, "changelist"), {
            "action": "delete_selected", "_selected_action": [self.outbox.pk], "post": "yes",
        }, secure=True)
        self.assertEqual(OrderEmailOutbox.objects.filter(pk=self.outbox.pk).values().get(), before)

    def test_outbox_denied_to_staff_even_with_model_permissions(self):
        self.client.force_login(self.staff)
        for action, pk in (("changelist", None), ("change", self.outbox.pk)):
            with self.subTest(action=action):
                self.assertEqual(self.client.get(self.url(OrderEmailOutbox, action, pk), secure=True).status_code, 403)

    def test_computed_amounts_use_original_model_properties(self):
        for model, record, expected in (
            (Cart, self.cart, Decimal("10.00")),
            (CartItem, self.cart_item, Decimal("10.00")),
            (Order, self.order, Decimal("10.00")),
            (OrderItem, self.order_item, Decimal("10.00")),
        ):
            with self.subTest(model=model.__name__):
                self.assertEqual(admin.site._registry[model].total_price(record), expected)
                self.assertIsNone(admin.site._registry[model].total_price(None))
