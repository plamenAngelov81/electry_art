from django.conf import settings
from django.middleware.csrf import get_token
from django.template.loader import get_template
from django.test import Client, RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils.translation import override


@override_settings(DEBUG=True, SECURE_SSL_REDIRECT=False)
class CookieNoticeTests(SimpleTestCase):
    def setUp(self):
        self.url = reverse("accept_cookie_notice")
        self.name = settings.COOKIE_NOTICE_NAME
        self.factory = RequestFactory()

    def render_notice(self, cookies=None):
        request = self.factory.get("/")
        request.COOKIES.update(cookies or {})
        return get_template("site_cookies/cookie_notice.html").render({"request": request, "csrf_token": get_token(request)})

    def test_post_sets_cookie(self):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.cookies[self.name].value, "1")

    def test_cookie_attributes(self):
        cookie = self.client.post(self.url).cookies[self.name]
        self.assertEqual(int(cookie["max-age"]), settings.COOKIE_NOTICE_AGE)
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertFalse(cookie["secure"])
        self.assertEqual(cookie["path"], "/")

    @override_settings(DEBUG=False)
    def test_production_cookie_is_secure(self):
        response = self.client.post(self.url, secure=True)
        self.assertTrue(response.cookies[self.name]["secure"])

    def test_same_host_redirect(self):
        target = "http://testserver/bg/?page=2"
        response = self.client.post(self.url, HTTP_REFERER=target)
        self.assertEqual(response.url, target)

    def test_missing_referer(self):
        self.assertEqual(self.client.post(self.url).url, "/")

    def test_external_redirect_is_blocked(self):
        for target in ("https://example.com/", "//example.com/", "javascript:alert(1)"):
            with self.subTest(target=target):
                self.assertEqual(self.client.post(self.url, HTTP_REFERER=target).url, "/")

    def test_https_downgrade_is_blocked(self):
        response = self.client.post(self.url, secure=True, HTTP_REFERER="http://testserver/")
        self.assertEqual(response.url, "/")

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_post_requires_csrf(self):
        response = Client(enforce_csrf_checks=True).post(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.name, response.cookies)

    def test_notice_visible_without_cookie(self):
        self.assertIn('class="cookie-notice"', self.render_notice())

    def test_notice_hidden_after_acceptance(self):
        self.assertNotIn('class="cookie-notice"', self.render_notice({self.name: "1"}))

    def test_invalid_cookie_value(self):
        self.assertIn('class="cookie-notice"', self.render_notice({self.name: "0"}))

    @override_settings(COOKIE_NOTICE_NAME="custom_notice")
    def test_configurable_cookie_name(self):
        response = self.client.post(self.url)
        self.assertEqual(response.cookies["custom_notice"].value, "1")
        self.assertNotIn('class="cookie-notice"', self.render_notice({"custom_notice": "1"}))
        self.assertIn('class="cookie-notice"', self.render_notice({self.name: "1"}))

    def test_acceptance_is_language_independent(self):
        for language in ("bg", "en"):
            with self.subTest(language=language), override(language):
                self.assertNotIn('class="cookie-notice"', self.render_notice({self.name: "1"}))
