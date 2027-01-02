"""Issue #44-E: correct order values and bounded queries in order reports."""

from datetime import date, datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from electry_art.orders.models import Order, OrderItem, OrderItemStatus
from electry_art.orders.reporting import order_amounts
from electry_art.orders.views import (
    Last7DaysOrdersListView,
    OrderHistoryView,
    PreviousMonthOrdersListView,
)


class OrderReportingTests(TestCase):
    NOW = datetime(2027, 1, 15, 12, tzinfo=datetime_timezone.utc)
    REPORTS = (
        ("new order", Last7DaysOrdersListView, Decimal("10.00"), Decimal("4.47")),
        ("previous-month-orders", PreviousMonthOrdersListView, Decimal("8.40"), Decimal("3.33")),
    )

    @classmethod
    def create_order(cls, suffix, *, created_at, paid, lines=()):
        order = Order.objects.create(
            user=cls.customer, order_serial_number=f"REPORT-44E-{suffix}",
            full_name="Reporting customer", address="Gabrovo", phone="0888000000",
            is_paid=paid, paid_at=created_at if paid else None,
        )
        Order.objects.filter(pk=order.pk).update(created_at=created_at)
        order.created_at = created_at
        for quantity, cancelled, price in lines:
            OrderItem.objects.create(
                order=order, product_name="Historical product",
                quantity=quantity, cancelled_quantity=cancelled,
                price=Decimal(price),
                status=OrderItemStatus.CANCELLED if quantity == cancelled else OrderItemStatus.ACTIVE,
            )
        return order

    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.customer = user_model.objects.create_user(
            username="report_customer", email="report-customer@example.com",
            password="Report-Test-44E!",
        )
        cls.staff = user_model.objects.create_superuser(
            username="report_admin", email="report-admin@example.com",
            password="Report-Test-44E!",
        )
        recent = cls.NOW - timedelta(days=1)
        previous = datetime(2026, 12, 15, 12, tzinfo=datetime_timezone.utc)

        # Historical prices (no Product FK required); partial and full cancellations.
        cls.paid = cls.create_order(
            "paid", created_at=recent, paid=True,
            lines=((3, 1, "2.50"), (4, 0, "1.25"), (2, 2, "99.99")),
        )
        cls.unpaid = cls.create_order(
            "unpaid", created_at=recent, paid=False,
            lines=((5, 2, "1.49"),),
        )
        cls.cancelled_paid = cls.create_order(
            "cancelled-paid", created_at=recent, paid=True,
            lines=((2, 2, "20.00"),),
        )
        cls.cancelled_unpaid = cls.create_order(
            "cancelled-unpaid", created_at=recent, paid=False,
            lines=((1, 1, "30.00"),),
        )
        cls.empty = cls.create_order("empty", created_at=recent, paid=False)
        cls.previous_paid = cls.create_order(
            "previous-paid", created_at=previous, paid=True,
            lines=((3, 0, "2.80"),),
        )
        cls.previous_unpaid = cls.create_order(
            "previous-unpaid", created_at=previous, paid=False,
            lines=((4, 1, "1.11"),),
        )
        cls.create_order(
            "outside-week", created_at=cls.NOW - timedelta(days=10), paid=True,
            lines=((1, 0, "50.00"),),
        )
        cls.create_order(
            "outside-month", created_at=datetime(2026, 11, 15, 12, tzinfo=datetime_timezone.utc),
            paid=False, lines=((1, 0, "60.00"),),
        )

    def recent_orders(self):
        return Order.objects.filter(created_at__gte=self.NOW - timedelta(days=7))

    def assert_amounts(self, values, paid, unpaid):
        self.assertIsInstance(values["paid_order_amount"], Decimal)
        self.assertIsInstance(values["unpaid_order_amount"], Decimal)
        self.assertEqual(values["paid_order_amount"], Decimal(paid))
        self.assertEqual(values["unpaid_order_amount"], Decimal(unpaid))

    def report_response(self, route, language="en", page=1, *, now=None):
        with override(language):
            url = reverse(route)
        with patch("electry_art.orders.views.timezone", wraps=timezone) as clock:
            clock.now.return_value = now or self.NOW
            return self.client.get(url, {"page": page}, secure=True)

    def test_order_total_without_prefetch(self):
        order = Order.objects.get(pk=self.paid.pk)
        with self.assertNumQueries(1):
            self.assertEqual(order.total_price, Decimal("10.00"))

    def test_prefetched_order_totals_require_no_additional_queries(self):
        expected = {
            self.paid.pk: Decimal("10.00"),
            self.unpaid.pk: Decimal("4.47"),
            self.cancelled_paid.pk: Decimal("0.00"),
            self.cancelled_unpaid.pk: Decimal("0.00"),
            self.empty.pk: Decimal("0.00"),
        }
        with self.assertNumQueries(2):
            orders = list(Order.objects.filter(pk__in=expected).prefetch_related("items"))
        with self.assertNumQueries(0):
            self.assertEqual({order.pk: order.total_price for order in orders}, expected)

    def test_paid_and_unpaid_amounts_use_one_database_query(self):
        orders = self.recent_orders().select_related("user").prefetch_related("items")
        with self.assertNumQueries(1):
            amounts = order_amounts(orders)
        self.assert_amounts(amounts, "10.00", "4.47")
        self.assertEqual(sum(amounts.values()), sum(order.total_price for order in orders))

    def test_empty_aggregate_returns_decimal_zeros(self):
        with self.assertNumQueries(1):
            amounts = order_amounts(Order.objects.filter(created_at__year=1999))
        self.assert_amounts(amounts, "0.00", "0.00")

    def test_missing_payment_group_returns_zero(self):
        for order, paid, unpaid in (
            (self.paid, "10.00", "0.00"),
            (self.unpaid, "0.00", "4.47"),
        ):
            with self.subTest(order=order.pk), self.assertNumQueries(1):
                self.assert_amounts(order_amounts(Order.objects.filter(pk=order.pk)), paid, unpaid)

    def test_payment_status_change_moves_order_between_groups(self):
        Order.objects.filter(pk=self.unpaid.pk).update(is_paid=True)
        self.assert_amounts(order_amounts(self.recent_orders()), "14.47", "0.00")

    def test_admin_totals_are_prefetched(self):
        request = RequestFactory().get("/")
        request.user = self.staff
        model_admin = admin.site._registry[Order]
        queryset = model_admin.get_queryset(request).filter(pk__in=(self.paid.pk, self.unpaid.pk))
        with self.assertNumQueries(2):
            orders = list(queryset)
        with self.assertNumQueries(0):
            self.assertEqual(
                {order.pk: model_admin.total_price(order) for order in orders},
                {self.paid.pk: Decimal("10.00"), self.unpaid.pk: Decimal("4.47")},
            )

    def test_customer_history_totals_are_prefetched(self):
        view = OrderHistoryView()
        request = RequestFactory().get("/")
        request.user = self.customer
        view.setup(request)
        with self.assertNumQueries(2):
            orders = list(view.get_queryset())
        with self.assertNumQueries(0):
            totals = {order.pk: order.total_price for order in orders}
        self.assertEqual(totals[self.paid.pk], Decimal("10.00"))
        self.assertEqual(totals[self.unpaid.pk], Decimal("4.47"))

    def test_report_context_and_page_queries_are_bounded(self):
        with patch("electry_art.orders.views.timezone", wraps=timezone) as clock:
            clock.now.return_value = self.NOW
            for route, view_class, paid, unpaid in self.REPORTS:
                with self.subTest(route=route):
                    request = RequestFactory().get("/")
                    request.user = self.staff
                    view = view_class()
                    view.setup(request)
                    view.object_list = view.get_queryset()
                    # One paginator COUNT and one aggregate for both payment groups.
                    with self.assertNumQueries(2):
                        context = view.get_context_data()
                    self.assert_amounts(context, paid, unpaid)
                    # Only this page's orders and related items are loaded.
                    with self.assertNumQueries(2):
                        orders = list(context["orders"])
                    with self.assertNumQueries(0):
                        total = sum(order.total_price for order in orders)
                    self.assertEqual(total, paid + unpaid)

    def test_report_totals_include_all_pages(self):
        self.client.force_login(self.staff)
        for route, view_class, paid, unpaid in self.REPORTS:
            with self.subTest(route=route):
                if view_class is Last7DaysOrdersListView:
                    created_at = self.NOW - timedelta(days=2)
                else:
                    created_at = datetime(2026, 12, 20, 12, tzinfo=datetime_timezone.utc)
                for index in range(21):
                    self.create_order(
                        f"{view_class.__name__}-{index}",
                        created_at=created_at + timedelta(seconds=index),
                        paid=True, lines=((1, 0, "1.00"),),
                    )
                for page in (1, 2):
                    response = self.report_response(route, page=page)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.context["page_obj"].number, page)
                    self.assertTrue(response.context["is_paginated"])
                    self.assert_amounts(response.context, paid + Decimal("21.00"), unpaid)

    def test_both_report_templates_are_localized(self):
        self.client.force_login(self.staff)
        labels = {
            "en": ("Total amount of paid orders", "Total amount of unpaid orders"),
            "bg": ("Обща сума на платените поръчки", "Обща сума на неплатените поръчки"),
        }
        for route, _, paid, unpaid in self.REPORTS:
            for language, translations in labels.items():
                with self.subTest(route=route, language=language):
                    response = self.report_response(route, language)
                    self.assertEqual(response.status_code, 200)
                    self.assert_amounts(response.context, paid, unpaid)
                    for label in translations:
                        self.assertContains(response, f"<strong>{label}:</strong>", html=True)
                    separator = "," if language == "bg" else "."
                    for amount in (paid, unpaid):
                        self.assertContains(response, f"{amount:.2f}".replace(".", separator) + " EUR")

    def test_reports_with_no_orders_show_zero_amounts(self):
        self.client.force_login(self.staff)
        now = datetime(2027, 7, 15, 12, tzinfo=datetime_timezone.utc)
        for route, _, _, _ in self.REPORTS:
            with self.subTest(route=route):
                response = self.report_response(route, now=now)
                self.assertEqual(response.status_code, 200)
                self.assert_amounts(response.context, "0.00", "0.00")
                self.assertEqual(list(response.context["orders"]), [])
                self.assertContains(response, "0.00 EUR", count=2)

    def test_previous_month_in_january_uses_previous_year(self):
        self.client.force_login(self.staff)
        response = self.report_response("previous-month-orders")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["from_date"], date(2026, 12, 1))
        self.assertEqual(response.context["to_date"], date(2026, 12, 31))
        self.assert_amounts(response.context, "8.40", "3.33")
