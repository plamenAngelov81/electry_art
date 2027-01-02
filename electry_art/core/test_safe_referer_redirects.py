"""Issue #44-D: safe Referer redirects without changing POST side effects."""

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils.translation import override

from electry_art.cart.models import CartItem
from electry_art.cart.utils import SessionCart
from electry_art.core.redirects import safe_referer_url
from electry_art.products.models import Like, Product, ProductColor, ProductMaterial, ProductType


@override_settings(ALLOWED_HOSTS=["testserver", "other.example"])
class SafeRefererURLTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.fallback = "/en/products/"

    def check_referer(self, target, expected, *, secure=True, host="testserver"):
        headers = {} if target is None else {"HTTP_REFERER": target}
        request = self.factory.post("/", secure=secure, HTTP_HOST=host, **headers)
        self.assertEqual(safe_referer_url(request, self.fallback), expected)

    def test_internal_root_relative_paths_preserve_query(self):
        for target in ("/", "/bg/products/?q=A%26B&page=2", "/en/wishlist/"):
            with self.subTest(target=target):
                self.check_referer(target, target)

    def test_same_host_absolute_urls(self):
        for secure, target in (
            (True, "https://testserver/bg/products/?page=2"),
            (False, "http://testserver/en/products/"),
            (False, "https://testserver/en/products/"),
        ):
            with self.subTest(target=target, secure=secure):
                self.check_referer(target, target, secure=secure)

    def test_missing_and_empty_referer(self):
        for target in (None, "", "   "):
            with self.subTest(target=target):
                self.check_referer(target, self.fallback)

    def test_external_host_even_if_in_allowed_hosts(self):
        for target in (
            "https://example.com/",
            "https://other.example/",
            "https://testserver.example.com/",
            "https://testserver@other.example/",
            "https://testserver:8443/",
        ):
            with self.subTest(target=target):
                self.check_referer(target, self.fallback)

    def test_exact_host_and_port(self):
        target = "https://testserver:8443/bg/"
        self.check_referer(target, target, host="testserver:8443")
        self.check_referer("https://testserver/bg/", self.fallback, host="testserver:8443")

    def test_https_downgrade(self):
        self.check_referer("http://testserver/", self.fallback)

    def test_malformed_and_ambiguous_urls(self):
        for target in (
            "//example.com/",
            "//testserver/",
            "///example.com/",
            "/\\example.com/",
            "/\t/example.com/",
            "/\n/example.com/",
            "https:///example.com/",
            "https://[invalid/",
            "javascript:alert(1)",
            "ftp://testserver/",
            "products/",
            "product list",
        ):
            with self.subTest(target=target):
                self.check_referer(target, self.fallback)


class SafeRefererViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.customer = get_user_model().objects.create_user(
            username="redirect_customer", email="redirect-customer@example.com",
            password="Redirect-Test-44!",
        )
        cls.product = Product.objects.create(
            name_en="Redirect product", name_bg="Тестов продукт",
            serial_number="REDIRECT-44", product_image="tests/redirect.jpg",
            type=ProductType.objects.create(name="Redirect category"),
            material=ProductMaterial.objects.create(name="Redirect material"),
            color=ProductColor.objects.create(name="Redirect color"),
            size="10x10", weight=Decimal("0.250"), price=Decimal("2.50"),
            is_available=True,
        )

    def post_action(self, route, language, target):
        with override(language):
            url = reverse(route, kwargs={"pk": self.product.pk})
        headers = {} if target is None else {"HTTP_REFERER": target}
        return self.client.post(url, secure=True, **headers)

    def check_action(self, route, language, target, expected=None):
        response = self.post_action(route, language, target)
        with override(language):
            fallback = reverse("product list")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, fallback if expected is None else expected)

    def test_guest_cart_preserves_internal_target(self):
        target = "/bg/products/?q=A%26B&page=2"
        self.check_action("add_to_cart", "bg", target, target)
        self.assertEqual(self.client.session[SessionCart.SESSION_KEY], {str(self.product.pk): 1})

    def test_guest_cart_unsafe_and_missing_referer(self):
        for quantity, target in enumerate(
            ("https://example.com/", "//example.com/", "", None), start=1,
        ):
            with self.subTest(target=target):
                self.check_action("add_to_cart", "bg", target)
                self.assertEqual(
                    self.client.session[SessionCart.SESSION_KEY],
                    {str(self.product.pk): quantity},
                )

    def test_registered_cart_internal_and_unsafe_referer(self):
        self.client.force_login(self.customer)
        target = "https://testserver/en/products/?page=2"
        self.check_action("add_to_cart", "en", target, target)
        self.assertEqual(CartItem.objects.get(cart__user=self.customer, product=self.product).quantity, 1)
        self.check_action("add_to_cart", "en", "https://example.com/")
        self.assertEqual(CartItem.objects.get(cart__user=self.customer, product=self.product).quantity, 2)
        self.check_action("add_to_cart", "en", None)
        self.assertEqual(CartItem.objects.get(cart__user=self.customer, product=self.product).quantity, 3)

    def test_unavailable_product_safe_redirect_without_add(self):
        Product.objects.filter(pk=self.product.pk).update(is_available=False)
        target = "/bg/products/?page=2"
        for authenticated in (False, True):
            with self.subTest(authenticated=authenticated):
                if authenticated:
                    self.client.force_login(self.customer)
                self.check_action("add_to_cart", "bg", target, target)
                self.check_action("add_to_cart", "bg", "https://example.com/")
                self.check_action("add_to_cart", "bg", None)
                self.assertFalse(CartItem.objects.filter(product=self.product).exists())
                self.assertNotIn(str(self.product.pk), self.client.session.get(SessionCart.SESSION_KEY, {}))

    def test_like_and_unlike_preserve_internal_target(self):
        self.client.force_login(self.customer)
        target = "/en/products/?page=2"
        self.check_action("toggle_like", "en", target, target)
        self.assertTrue(Like.objects.filter(user=self.customer, product=self.product).exists())
        self.check_action("toggle_like", "en", target, target)
        self.assertFalse(Like.objects.filter(user=self.customer, product=self.product).exists())

    def test_like_and_unlike_with_unsafe_and_missing_referer(self):
        self.client.force_login(self.customer)
        for index, target in enumerate(("https://example.com/", "http://testserver/", "", None)):
            with self.subTest(target=target):
                self.check_action("toggle_like", "bg", target)
                self.assertEqual(
                    Like.objects.filter(user=self.customer, product=self.product).exists(),
                    index % 2 == 0,
                )

    def test_cookie_notice_preserves_cookie_and_safe_redirect(self):
        with override("en"):
            url = reverse("accept_cookie_notice")
        for target, expected in (("/en/products/?page=2", "/en/products/?page=2"), ("//example.com/", "/")):
            with self.subTest(target=target):
                response = self.client.post(url, secure=True, HTTP_REFERER=target)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, expected)
                self.assertEqual(response.cookies[settings.COOKIE_NOTICE_NAME].value, "1")
