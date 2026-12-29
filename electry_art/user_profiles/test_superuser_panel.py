"""Regression coverage for the grouped, bilingual superuser dashboard."""

from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.translation import override

from electry_art.orders.models import Order, OrderEmailOutbox, OrderEmailStatus
from electry_art.products.models import Product, ProductColor, ProductMaterial, ProductType


class PanelFormsParser(HTMLParser):
    """Record individual forms so a CSRF token elsewhere cannot satisfy a test."""

    def __init__(self):
        super().__init__()
        self.forms = {}
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.current = {"attrs": attrs, "inputs": [], "labels": [], "buttons": []}
            self.forms[attrs.get("action")] = self.current
        elif self.current is not None:
            if tag in ("input", "label", "button"):
                self.current[{"input": "inputs", "label": "labels", "button": "buttons"}[tag]].append(attrs)

    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


class SuperuserDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.admin = user_model.objects.create_superuser(
            username="dashboard_admin", email="dashboard-admin@example.com", password="DashboardTest123!"
        )
        cls.staff = user_model.objects.create_user(
            username="dashboard_staff", email="dashboard-staff@example.com", is_staff=True
        )
        cls.customer = user_model.objects.create_user(
            username="dashboard_customer", email="dashboard-customer@example.com", password="DashboardTest123!"
        )
        cls.inactive_admin = user_model.objects.create_superuser(
            username="dashboard_inactive", email="dashboard-inactive@example.com", is_active=False
        )
        category = ProductType.objects.create(name_en="Panel Type", name_bg="Панел тип")
        material = ProductMaterial.objects.create(name_en="Panel Material", name_bg="Панел материал")
        color = ProductColor.objects.create(name_en="Panel Color", name_bg="Панел цвят")
        cls.product = Product.objects.create(
            name_en="Panel Product", name_bg="Панел продукт",
            serial_number="PANEL-TEST-1", type=category, material=material, color=color,
            size="100x100", weight="0.500", price="10.00", product_image="tests/panel.png",
        )
        cls.order = Order.objects.create(
            order_serial_number="PANEL-ORDER-1", user=cls.customer, full_name="Test Customer",
            address="Gabrovo", phone="0888000000", user_email=cls.customer.email, is_paid=True,
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_superuser_can_open_dashboard_without_caching(self):
        response = self.client.get(reverse("superuser_panel"))
        self.assertTemplateUsed(response, "user_profile/superuser_panel.html")
        self.assertContains(response, 'class="superuser-dashboard"')
        self.assertContains(response, 'class="dashboard-card"', count=4)
        self.assertIn("no-store", response["Cache-Control"])

    def test_anonymous_redirects_to_login(self):
        self.client.logout()
        target = reverse("superuser_panel")
        response = self.client.get(target)
        self.assertEqual(response.status_code, 302)
        location = urlsplit(response["Location"])
        self.assertEqual(location.path, reverse("account_login"))
        self.assertEqual(parse_qs(location.query)["next"], [target])

    def test_regular_user_and_staff_cannot_access_dashboard(self):
        for account in (self.customer, self.staff):
            with self.subTest(account=account.username):
                self.client.force_login(account)
                self.assertEqual(self.client.get(reverse("superuser_panel")).status_code, 403)

    def test_inactive_superuser_cannot_access_dashboard(self):
        self.client.force_login(self.inactive_admin)
        response = self.client.get(reverse("superuser_panel"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(urlsplit(response["Location"]).path, reverse("account_login"))

    def test_dashboard_links_preserve_all_grouped_destinations(self):
        response = self.client.get(reverse("superuser_panel"))
        for route in (
            "product create", "photo create", "props list", "new order",
            "previous-month-orders", "failed_order_emails", "inquiry-list",
        ):
            with self.subTest(route=route):
                self.assertContains(response, f'href="{reverse(route)}"', count=1)
        for route in ("type create", "material create", "color create"):
            self.assertNotContains(response, f'href="{reverse(route)}"')

    def test_product_properties_still_expose_creation_routes(self):
        response = self.client.get(reverse("props list"))
        for route in ("type create", "material create", "color create"):
            self.assertContains(response, f'href="{reverse(route)}"')

    def test_search_forms_keep_methods_fields_and_accessible_labels(self):
        response = self.client.get(reverse("superuser_panel"))
        parser = PanelFormsParser()
        parser.feed(response.content.decode())
        cases = (
            ("product_serial_search", "get", "serial_number", "text", Product._meta.get_field("serial_number").max_length),
            ("order_serial_search", "get", "serial_number", "text", Order._meta.get_field("order_serial_number").max_length),
            ("user_email_search", "post", "email", "email", 254),
        )
        for route, method, name, input_type, max_length in cases:
            with self.subTest(route=route):
                form = parser.forms[reverse(route)]
                self.assertEqual(form["attrs"]["method"], method)
                inputs = [item for item in form["inputs"] if item.get("name") == name]
                self.assertEqual(len(inputs), 1)
                field = inputs[0]
                self.assertEqual(field["type"], input_type)
                self.assertEqual(field["maxlength"], str(max_length))
                self.assertIn("required", field)
                self.assertTrue(field["placeholder"])
                self.assertTrue(any(label.get("for") == field["id"] for label in form["labels"]))
                self.assertTrue(any(
                    button.get("type") == "submit" and button.get("aria-label") for button in form["buttons"]
                ))
                self.assertEqual(
                    any(item.get("name") == "csrfmiddlewaretoken" for item in form["inputs"]),
                    method == "post",
                )

    def test_product_serial_search_reaches_product(self):
        response = self.client.get(reverse("product_serial_search"), {"serial_number": self.product.serial_number})
        self.assertRedirects(response, reverse("product details", kwargs={"slug": self.product.slug}),
                             fetch_redirect_response=False)

    def test_order_serial_search_reaches_order(self):
        response = self.client.get(reverse("order_serial_search"), {"serial_number": self.order.order_serial_number})
        self.assertRedirects(response, reverse("order_detail", kwargs={"pk": self.order.pk}),
                             fetch_redirect_response=False)

    def test_user_email_search_uses_post_and_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        response = client.get(reverse("superuser_panel"))
        parser = PanelFormsParser()
        parser.feed(response.content.decode())
        url = reverse("user_email_search")
        token = next(item["value"] for item in parser.forms[url]["inputs"]
                     if item["name"] == "csrfmiddlewaretoken")
        data = {"email": self.customer.email.upper()}
        self.assertEqual(client.post(url, data).status_code, 403)
        response = client.post(url, {**data, "csrfmiddlewaretoken": token})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["account"].pk for item in response.context["results"]], [self.customer.pk])
        self.assertIn("no-store", response["Cache-Control"])

    def test_empty_failed_email_list_remains_accessible(self):
        response = self.client.get(reverse("superuser_panel"))
        self.assertEqual(response.context["failed_email_count"], 0)
        self.assertContains(response, f'href="{reverse("failed_order_emails")}"', count=1)
        self.assertNotContains(response, 'class="failed-email-alert"')
        self.assertEqual(self.client.get(reverse("failed_order_emails")).status_code, 200)

    def test_failed_email_warning_is_localized_and_link_is_unique(self):
        OrderEmailOutbox.objects.create(
            order=self.order, recipient=self.customer.email, subject="Confirmation",
            message="Test", status=OrderEmailStatus.FAILED,
        )
        for language, warning, instruction in (
            ("en", "Failed order confirmation emails: 1", "Manual sending required."),
            ("bg", "Неуспешно изпратени потвърждения на поръчки: 1", "Необходимо е ръчно изпращане."),
        ):
            with self.subTest(language=language), override(language):
                response = self.client.get(reverse("superuser_panel"))
                self.assertEqual(response.context["failed_email_count"], 1)
                self.assertContains(response, warning)
                self.assertContains(response, instruction)
                self.assertContains(response, 'class="failed-email-alert"', count=1)
                self.assertContains(response, f'href="{reverse("failed_order_emails")}"', count=1)

    def test_english_and_bulgarian_labels_and_breadcrumbs(self):
        translations = (
            ("SuperUser Panel", "Административен панел"), ("Products", "Продукти"),
            ("Create Product", "Създай продукт"), ("Add photos", "Добавяне на снимки"),
            ("Categories, materials and colors", "Категории, материали и цветове"), ("Search", "Търсене"),
            ("Product serial number", "Сериен номер на продукт"),
            ("Order serial number", "Сериен номер на поръчка"), ("User email", "Имейл на потребител"),
            ("Serial number...", "Сериен номер..."), ("Order serial number...", "Сериен номер на поръчка..."),
            ("Enter email", "Въведете имейл"), ("Orders", "Поръчки"),
            ("Orders from the last 7 days", "Поръчки от последните 7 дни"),
            ("Orders from the previous month", "Поръчки от предходния месец"),
            ("Failed emails", "Неуспешни имейли"), ("Inquiries", "Запитвания"),
            ("Customer Inquiries", "Клиентски запитвания"),
        )
        for index, language in enumerate(("en", "bg")):
            with self.subTest(language=language), override(language):
                response = self.client.get(reverse("superuser_panel"))
                panel = response.content.decode().split('<section class="superuser-dashboard"', 1)[1]
                for pair in translations:
                    self.assertIn(pair[index], panel)
                self.assertEqual(len(response.context["breadcrumbs"]), 2)
                self.assertEqual(response.context["breadcrumbs"][0]["url"], reverse("index"))
                self.assertEqual(str(response.context["breadcrumbs"][0]["title"]), ("Home", "Начало")[index])
                self.assertEqual(str(response.context["breadcrumbs"][1]["title"]), translations[0][index])
                self.assertEqual(response.context["breadcrumbs"][1]["url"], "")
