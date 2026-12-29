"""Issue #40 H.5: account closure, session revocation and concurrent writes."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event, current_thread
from time import monotonic, sleep
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model, SESSION_KEY
from django.contrib.auth.models import Group, Permission
from django.contrib.auth.hashers import make_password
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.views import PasswordResetConfirmView
from django.db import close_old_connections, connection, transaction
from django.db.models import QuerySet
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.utils.translation import override

from electry_art.cart.models import Cart, CartItem
from electry_art.orders.models import Order, OrderItem
from electry_art.products.models import Product, ProductColor, ProductMaterial, ProductType, Like
from electry_art.site_support.models import Inquiry
from electry_art.user_profiles.account_lock import lock_active_session_user
from electry_art.user_profiles.forms import AccountLoginForm
from electry_art.user_profiles.models import Address


User = get_user_model()
PASSWORD = "H5-safe-test-Password!  "
NEW_PASSWORD = "Another-test-password-74!"
CONFIRM = {"password": PASSWORD, "confirm": "on"}
ADDRESS = {
    "country": "Bulgaria", "town": "Gabrovo", "address": "Example Street 10",
    "phone_num": "+359 88 123 4567",
}
ACTIONS = ("account_deactivate", "account_delete")


def make_user():
    return User.objects.create_user(
        username="closure_customer", email="closure@example.com",
        password=PASSWORD, first_name="Peter", last_name="Smith",
    )


def make_product():
    return Product.objects.create(
        name_en="Closure Test Product", name_bg="Тестов продукт",
        description_en="Test description", description_bg="Описание",
        serial_number="H5-TEST", type=ProductType.objects.create(name="H5 Type"),
        material=ProductMaterial.objects.create(name="H5 Wood"),
        color=ProductColor.objects.create(name="H5 Brown"),
        size="10x10", weight="1.000", price=Decimal("10.00"),
        product_image="test_images/product.jpg", is_available=True,
    )


def reset_url(user):
    user.refresh_from_db()
    return reverse("password_reset_confirm", kwargs={
        "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
        "token": default_token_generator.make_token(user),
    })


class AccountManagementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = make_user()
        cls.other = User.objects.create_user(
            username="closure_other", email="other@example.com", password=PASSWORD,
        )
        cls.staff = User.objects.create_user(
            username="closure_staff", email="staff@example.com", password=PASSWORD, is_staff=True,
        )
        cls.admin = User.objects.create_superuser(
            username="closure_admin", email="admin@example.com", password=PASSWORD,
        )
        cls.product = make_product()
        cls.address = Address.objects.create(user=cls.user, is_default=True, **ADDRESS)
        cls.cart = Cart.objects.create(user=cls.user)
        cls.cart_item = CartItem.objects.create(cart=cls.cart, product=cls.product, quantity=2)
        cls.like = Like.objects.create(user=cls.user, product=cls.product)
        cls.other_like = Like.objects.create(user=cls.other, product=cls.product)
        cls.group = Group.objects.create(name="H5 test customers")
        cls.permission = Permission.objects.get(codename="view_address", content_type__app_label="user_profiles")
        cls.user.groups.add(cls.group)
        cls.user.user_permissions.add(cls.permission)
        cls.order = Order.objects.create(
            user=cls.user, order_serial_number="H5-ORDER", full_name="Peter Smith",
            address=ADDRESS["address"], phone=ADDRESS["phone_num"], user_email=cls.user.email,
            is_paid=True,
        )
        cls.order_item = OrderItem.objects.create(
            order=cls.order, product=cls.product, product_name=cls.product.name,
            quantity=2, price=Decimal("10.00"),
        )
        cls.inquiry = Inquiry.objects.create(email=cls.user.email, message="Support request")

    def setUp(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        self.client.force_login(self.user)

    def perform(self, route, payload=None, client=None, **kwargs):
        return (client or self.client).post(
            reverse(route), CONFIRM if payload is None else payload, **kwargs,
        )

    def assert_active_and_unchanged(self, original_hash):
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertIsNone(self.user.deleted_at)
        self.assertEqual(self.user.password, original_hash)
        self.assertTrue(Address.objects.filter(pk=self.address.pk).exists())
        self.assertTrue(Cart.objects.filter(pk=self.cart.pk).exists())
        self.assertTrue(Like.objects.filter(pk=self.like.pk).exists())
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

    def test_both_get_pages_are_confirmation_only_and_not_cached(self):
        original_hash = self.user.password
        for route in ACTIONS:
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response.headers["Cache-Control"])
                self.assertContains(response, 'type="password"')
                self.assertContains(response, 'autocomplete="current-password"')
                self.assertContains(response, 'type="checkbox"')
                self.assertContains(response, "css/users/account_management.css")
                self.assertTemplateUsed(response, "user_profile/_account_action_form.html")
                self.assertContains(response, reverse("account_details"))
                self.assertTrue(response.context["form"].fields["password"].required)
                self.assertTrue(response.context["form"].fields["confirm"].required)
                self.assertFalse(response.context["form"].fields["password"].strip)
                self.assert_active_and_unchanged(original_hash)

    def test_both_require_password(self):
        for route in ACTIONS:
            with self.subTest(route=route):
                response = self.perform(route, {"confirm": "on"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["form"].errors.as_data()["password"][0].code, "required")
                self.assert_active_and_unchanged(self.user.password)

    def test_both_require_confirmation(self):
        for route in ACTIONS:
            for confirm in ({}, {"confirm": "false"}, {"confirm": "0"}, {"confirm": "off"}, {"confirm": "invalid"}):
                with self.subTest(route=route, confirm=confirm):
                    response = self.perform(route, {"password": PASSWORD, **confirm})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.context["form"].errors.as_data()["confirm"][0].code, "required")
                    self.assertNotContains(response, PASSWORD)
                    self.assert_active_and_unchanged(self.user.password)

    def test_both_reject_wrong_password_and_do_not_echo_password(self):
        original_hash = self.user.password
        for route in ACTIONS:
            with self.subTest(route=route):
                response = self.perform(route, {"password": PASSWORD.strip(), "confirm": "on"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["form"].errors.as_data()["password"][0].code, "incorrect_password")
                self.assertNotContains(response, PASSWORD.strip())
                self.assert_active_and_unchanged(original_hash)

    def test_anonymous_cannot_open_or_post_either_page(self):
        self.client.logout()
        for route in ACTIONS:
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(route)).status_code, 302)
                self.assertEqual(self.perform(route).status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_csrf_required_for_both_actions(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        for route in ACTIONS:
            with self.subTest(route=route):
                self.assertEqual(self.perform(route, client=client).status_code, 403)
        self.assert_active_and_unchanged(self.user.password)

    def test_other_http_methods_do_not_close_account(self):
        for route in ACTIONS:
            for method in ("put", "patch", "delete"):
                with self.subTest(route=route, method=method):
                    self.assertEqual(getattr(self.client, method)(reverse(route)).status_code, 405)
        self.assert_active_and_unchanged(self.user.password)

    def test_staff_and_superuser_cannot_close_own_accounts(self):
        for account in (self.staff, self.admin):
            self.client.force_login(account)
            for route in ACTIONS:
                with self.subTest(account=account.pk, route=route):
                    self.assertEqual(self.client.get(reverse(route)).status_code, 403)
                    self.assertEqual(self.perform(route).status_code, 403)
                    self.assertEqual(self.perform(route, {}).status_code, 403)
                    self.assertNotContains(self.client.get(reverse("account_details")), reverse(route))
            account.refresh_from_db()
            self.assertTrue(account.is_active)
            self.assertIsNone(account.deleted_at)

    def test_direct_post_cannot_close_account_promoted_after_authentication(self):
        # The account is checked anew at POST time, not just at page rendering.
        self.assertEqual(self.client.get(reverse("account_delete")).status_code, 200)
        User.objects.filter(pk=self.user.pk).update(is_superuser=True)
        for route in ACTIONS:
            self.assertEqual(self.perform(route).status_code, 403)
        self.assert_active_and_unchanged(self.user.password)

    def test_deactivation_preserves_account_and_related_records(self):
        records = [Address.objects.filter(pk=self.address.pk), Cart.objects.filter(pk=self.cart.pk),
                   CartItem.objects.filter(pk=self.cart_item.pk), Like.objects.filter(pk=self.like.pk),
                   Order.objects.filter(pk=self.order.pk), OrderItem.objects.filter(pk=self.order_item.pk),
                   Inquiry.objects.filter(pk=self.inquiry.pk)]
        before = [q.values().get() for q in records]
        original_hash = self.user.password
        self.assertRedirects(self.perform("account_deactivate"), reverse("index"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertIsNone(self.user.deleted_at)
        self.assertEqual(self.user.email, "closure@example.com")
        self.assertEqual((self.user.first_name, self.user.last_name), ("Peter", "Smith"))
        self.assertNotEqual(self.user.password, original_hash)
        self.assertTrue(self.user.check_password(PASSWORD))
        self.assertEqual([q.values().get() for q in records], before)
        self.assertTrue(self.user.groups.filter(pk=self.group.pk).exists())
        self.assertTrue(self.user.user_permissions.filter(pk=self.permission.pk).exists())
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertFalse(self.client.login(username=self.user.username, password=PASSWORD))

    def test_permanent_delete_clears_likes_and_permissions_not_other_users_data(self):
        before = [Order.objects.filter(pk=self.order.pk).values().get(),
                  OrderItem.objects.filter(pk=self.order_item.pk).values().get(),
                  Inquiry.objects.filter(pk=self.inquiry.pk).values().get()]
        self.assertRedirects(self.perform("account_delete"), reverse("index"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertIsNotNone(self.user.deleted_at)
        self.assertFalse(self.user.has_usable_password())
        self.assertTrue(self.user.email.endswith("@deleted.invalid"))
        self.assertFalse(self.user.addresses.exists())
        self.assertFalse(Cart.objects.filter(user=self.user).exists())
        self.assertFalse(self.user.likes.exists())
        self.assertFalse(self.user.groups.exists())
        self.assertFalse(self.user.user_permissions.exists())
        self.assertTrue(Like.objects.filter(pk=self.other_like.pk).exists())
        self.assertTrue(Product.objects.filter(pk=self.product.pk).exists())
        self.assertTrue(Group.objects.filter(pk=self.group.pk).exists())
        self.assertEqual(before, [Order.objects.filter(pk=self.order.pk).values().get(),
                                 OrderItem.objects.filter(pk=self.order_item.pk).values().get(),
                                 Inquiry.objects.filter(pk=self.inquiry.pk).values().get()])
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_deactivation_invalidates_all_old_sessions_even_after_restore(self):
        other_browser = Client()
        other_browser.force_login(self.user)
        unvisited_browser = Client()
        unvisited_browser.force_login(self.user)
        self.perform("account_deactivate")
        self.assertEqual(other_browser.get(reverse("account_details")).status_code, 302)

        admin_client = Client()
        admin_client.force_login(self.staff)
        self.assertEqual(admin_client.post(reverse("account_restore", args=[self.user.pk]), {"confirm": "on"}, follow=True).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        # This browser never visited during deactivation; its old hash is revoked.
        self.assertEqual(unvisited_browser.get(reverse("account_details")).status_code, 302)
        self.assertNotIn(SESSION_KEY, unvisited_browser.session)
        self.assertEqual(other_browser.get(reverse("account_details")).status_code, 302)
        self.assertTrue(unvisited_browser.login(username=self.user.username, password=PASSWORD))
        self.assertEqual(unvisited_browser.get(reverse("account_details")).status_code, 200)

    def test_delete_invalidates_other_session(self):
        other_browser = Client()
        other_browser.force_login(self.user)
        self.perform("account_delete")
        self.assertEqual(other_browser.get(reverse("account_details")).status_code, 302)

    def test_old_reset_link_stays_invalid_after_deactivate_and_restore(self):
        reset_client = Client()
        original_path = reset_url(self.user)
        form_path = reset_client.get(original_path).url
        self.assertTrue(reset_client.get(form_path).context["validlink"])
        self.perform("account_deactivate")
        admin_client = Client()
        admin_client.force_login(self.staff)
        self.assertEqual(admin_client.post(reverse("account_restore", args=[self.user.pk]), {"confirm": "on"}, follow=True).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertFalse(reset_client.get(original_path).context["validlink"])
        response = reset_client.post(form_path, {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})
        self.assertFalse(response.context["validlink"])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_old_reset_link_cannot_restore_password_after_delete(self):
        reset_client = Client()
        form_path = reset_client.get(reset_url(self.user)).url
        self.perform("account_delete")
        response = reset_client.post(form_path, {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD})
        self.assertFalse(response.context["validlink"])
        self.user.refresh_from_db()
        self.assertFalse(self.user.has_usable_password())

    def test_deactivation_english_success_is_shown_once_on_home_page(self):
        response = self.perform("account_deactivate", follow=True)
        self.assertContains(response, "Your account has been deactivated successfully.")
        self.assertContains(response, 'class="index-notice index-notice-success"')
        self.assertNotContains(self.client.get(reverse("index")), "Your account has been deactivated successfully.")

    def test_delete_bulgarian_success_is_shown_once_on_home_page(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "bg"
        with override("bg"):
            response = self.perform("account_delete", follow=True)
            self.assertContains(response, "Акаунтът ви е окончателно изтрит успешно.")
            self.assertNotContains(self.client.get(reverse("index")), "Акаунтът ви е окончателно изтрит успешно.")

    def test_bulgarian_forms_breadcrumbs_and_field_errors(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "bg"
        with override("bg"):
            for route, heading in (("account_deactivate", "Деактивиране на акаунта"),
                                   ("account_delete", "Окончателно изтриване на акаунта")):
                with self.subTest(route=route):
                    response = self.client.get(reverse(route))
                    self.assertContains(response, heading)
                    self.assertContains(response, "Текуща парола")
                    self.assertContains(response, "Отказ")
                    self.assertEqual(str(response.context["breadcrumbs"][-1]["title"]), heading)
                    self.assertEqual(response.context["breadcrumbs"][1]["url"], reverse("account_details"))
                    response = self.perform(route, {"password": "wrong"})
                    self.assertContains(response, "Неправилна парола.")
                    self.assertContains(response, "Моля, потвърдете това действие.")

    def test_english_forms_breadcrumbs_and_warnings(self):
        for route, heading in (("account_deactivate", "Deactivate account"),
                               ("account_delete", "Permanently delete account")):
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertContains(response, heading)
                self.assertEqual(str(response.context["breadcrumbs"][-1]["title"]), heading)
                self.assertContains(response, "Current password")
                self.assertContains(response, "Cancel")

    def test_deactivation_audited_after_commit_without_secrets(self):
        with patch("electry_art.user_profiles.views.audit_logger") as audit:
            log = audit.info
            with self.captureOnCommitCallbacks(execute=True):
                self.perform("account_deactivate")
                log.assert_not_called()
            log.assert_called_once_with("%s actor_id=%s target_user_id=%s ip=%s",
                                        "ACCOUNT_DEACTIVATED", self.user.pk, self.user.pk, "127.0.0.1")
            self.assertNotIn(PASSWORD, str(log.call_args))
            self.assertNotIn(self.user.email, str(log.call_args))

    def test_deletion_audited_after_commit_without_secrets(self):
        with patch("electry_art.user_profiles.views.audit_logger") as audit:
            log = audit.info
            with self.captureOnCommitCallbacks(execute=True):
                self.perform("account_delete")
                log.assert_not_called()
            log.assert_called_once_with("%s actor_id=%s target_user_id=%s ip=%s",
                                        "ACCOUNT_DELETED", self.user.pk, self.user.pk, "127.0.0.1")

    def test_invalid_confirmation_does_not_log_success(self):
        with patch("electry_art.user_profiles.views.audit_logger") as audit:
            log = audit.info
            with self.captureOnCommitCallbacks(execute=True):
                for route in ACTIONS:
                    self.perform(route, {"password": "wrong"})
            log.assert_not_called()

    def test_deletion_rolls_back_if_like_cleanup_fails(self):
        old_hash = self.user.password
        with patch("django.db.models.query.QuerySet.delete", autospec=True) as delete:
            # Account anonymization and cleanup are one transaction; force a
            # failure specifically after the earlier cleanup operations.
            def fail_on_like(queryset):
                if queryset.model is Like:
                    raise RuntimeError("test cleanup failure")
                return original_delete(queryset)
            delete.side_effect = fail_on_like
            with patch("electry_art.user_profiles.views.audit_logger") as audit:
                log = audit.info
                with self.captureOnCommitCallbacks(execute=True):
                    with self.assertRaises(RuntimeError):
                        self.perform("account_delete")
                log.assert_not_called()
        self.assert_active_and_unchanged(old_hash)
        self.assertEqual(self.user.email, "closure@example.com")
        self.assertTrue(self.user.groups.filter(pk=self.group.pk).exists())
        self.assertTrue(self.user.user_permissions.filter(pk=self.permission.pk).exists())


# Save an unpatched reference for the rollback regression test.
original_delete = QuerySet.delete


class AccountClosureConcurrencyTests(TransactionTestCase):
    """Real PostgreSQL row-lock tests with an independent authenticated request."""

    def setUp(self):
        if connection.vendor != "postgresql":
            self.skipTest("Account closure concurrency requires PostgreSQL")
        self.user = make_user()
        self.product = make_product()
        self.address = Address.objects.create(user=self.user, is_default=True, **ADDRESS)
        self.cart = Cart.objects.create(user=self.user)
        CartItem.objects.create(cart=self.cart, product=self.product, quantity=1)
        self.client.force_login(self.user)
        self.stale_client = Client()
        self.stale_client.force_login(self.user)

    def _after_delete(self, request_path, data=None, method="post", lock_path=None, original=None):
        """Pause while a stale session is waiting on the uncommitted deletion."""
        lock_path = lock_path or "electry_art.user_profiles.account_lock.lock_active_session_user"
        original = original or lock_active_session_user
        waiting = Event()
        worker_pid = []

        def observed_lock(*args, **kwargs):
            if current_thread().name.startswith("h5-stale"):
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pid.append(cursor.fetchone()[0])
                waiting.set()
            return original(*args, **kwargs)

        def stale_request():
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                    cursor.execute("SET statement_timeout = '15s'")
                return getattr(self.stale_client, method)(request_path, data or {})
            finally:
                connection.close()

        with patch(lock_path, autospec=True, side_effect=observed_lock):
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="h5-stale") as pool:
                with transaction.atomic():
                    response = self.client.post(reverse("account_delete"), CONFIRM)
                    self.assertEqual(response.status_code, 302)
                    future = pool.submit(stale_request)
                    self.assertTrue(waiting.wait(timeout=10), "Stale request did not reach account lock")
                    # Confirm actual contention on the live PostgreSQL connection.
                    deadline = monotonic() + 5
                    blocked = False
                    while monotonic() < deadline and not future.done():
                        with connection.cursor() as cursor:
                            cursor.execute("SELECT cardinality(pg_blocking_pids(%s))", [worker_pid[0]])
                            if cursor.fetchone()[0] > 0:
                                blocked = True
                                break
                        sleep(0.01)
                    self.assertTrue(blocked, "Stale request was not blocked by the account row lock")
                # The deletion committed. Stale requests must now fail closed.
                response = future.result(timeout=15)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertFalse(self.user.has_usable_password())
        self.assertIsNotNone(self.user.deleted_at)
        self.assertIsNone(self.user.first_name)
        self.assertIsNone(self.user.last_name)
        self.assertTrue(self.user.email.endswith("@deleted.invalid"))
        self.assertFalse(self.user.addresses.exists())
        self.assertFalse(Cart.objects.filter(user=self.user).exists())
        self.assertFalse(self.user.likes.exists())
        return response

    def test_profile_update_waits_and_cannot_reintroduce_personal_data(self):
        response = self._after_delete(reverse("account_edit"), {
            "email": self.user.email, "first_name": "Peter", "last_name": "Smith",
        })
        self.assertEqual(response.status_code, 403)

    def test_password_change_waits_and_cannot_set_usable_password(self):
        response = self._after_delete(reverse("change_password"), {
            "old_password": PASSWORD, "new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD,
        })
        self.assertEqual(response.status_code, 403)

    def test_address_creation_waits_and_cannot_recreate_address(self):
        self.assertEqual(self._after_delete(reverse("address_add"), ADDRESS).status_code, 403)

    def test_address_update_waits_and_cannot_recreate_address(self):
        self.assertEqual(self._after_delete(reverse("address edit", args=[self.address.pk]), ADDRESS).status_code, 403)

    def test_address_delete_waits_and_rejects_stale_request(self):
        self.assertEqual(self._after_delete(reverse("address delete", args=[self.address.pk])).status_code, 403)

    def test_like_creation_waits_and_cannot_recreate_like(self):
        self.assertEqual(self._after_delete(reverse("toggle_like", args=[self.product.pk])).status_code, 403)

    def test_cart_add_waits_and_cannot_recreate_cart(self):
        self.assertEqual(self._after_delete(reverse("add_to_cart", args=[self.product.pk])).status_code, 403)

    def test_cart_remove_waits_and_cannot_recreate_cart(self):
        self.assertEqual(self._after_delete(reverse("remove_from_cart", args=[self.product.pk])).status_code, 403)

    def test_cart_update_waits_and_cannot_recreate_cart(self):
        self.assertEqual(self._after_delete(reverse("update_cart_item", args=[self.product.pk]), {"quantity": 3}).status_code, 403)

    def test_cart_get_waits_and_cannot_recreate_cart(self):
        self.assertEqual(self._after_delete(reverse("cart_view"), method="get").status_code, 403)

    def test_checkout_waits_and_does_not_create_new_order_after_delete(self):
        with patch("electry_art.orders.views.stripe.checkout.Session.create") as stripe_create:
            response = self._after_delete(
                reverse("checkout"), {"delivery_address": self.address.pk},
                lock_path="electry_art.orders.views.lock_active_session_user",
            )
            self.assertEqual(response.status_code, 403)
            stripe_create.assert_not_called()
        self.assertFalse(Order.objects.filter(user=self.user).exists())

    def test_duplicate_account_action_waits_and_rejects_stale_session(self):
        response = self._after_delete(
            reverse("account_deactivate"), CONFIRM,
            lock_path="electry_art.user_profiles.views.lock_active_session_user",
        )
        self.assertEqual(response.status_code, 403)

    def test_password_reset_waits_revalidates_token_and_cannot_set_password(self):
        self.stale_client = Client()
        form_path = self.stale_client.get(reset_url(self.user)).url
        self.assertTrue(self.stale_client.get(form_path).context["validlink"])
        response = self._after_delete(
            form_path, {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD},
            lock_path="django.contrib.auth.views.PasswordResetConfirmView.get_user",
            original=PasswordResetConfirmView.get_user,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["validlink"])

    @override_settings(PASSWORD_HASHERS=[
        "django.contrib.auth.hashers.PBKDF2PasswordHasher",
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ])
    def test_login_with_legacy_hash_waits_and_cannot_reintroduce_password(self):
        # An older password hash would ordinarily be automatically upgraded by
        # Django's authentication backend after successful password validation.
        self.user.password = make_password(PASSWORD, hasher="md5")
        self.user.save(update_fields=["password"])
        self.client.force_login(self.user)
        self.stale_client = Client()
        response = self._after_delete(
            reverse("account_login"), {"username": self.user.username, "password": PASSWORD},
            lock_path="electry_art.user_profiles.forms.AccountLoginForm.clean",
            original=AccountLoginForm.clean,
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SESSION_KEY, self.stale_client.session)

    def test_request_authenticated_before_deactivation_stays_revoked_after_restore(self):
        staff = User.objects.create_user(
            username="race_staff", email="race-staff@example.com", password=PASSWORD, is_staff=True,
        )
        admin_client = Client()
        admin_client.force_login(staff)
        ready, resume = Event(), Event()

        def paused_lock(request):
            ready.set()
            if not resume.wait(timeout=10):
                raise RuntimeError("Timed out waiting to resume stale mutation")
            return lock_active_session_user(request)

        def stale_request():
            try:
                return self.stale_client.post(reverse("address_add"), {**ADDRESS, "address": "New Street 20"})
            finally:
                connection.close()

        with patch("electry_art.user_profiles.account_lock.lock_active_session_user", side_effect=paused_lock):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(stale_request)
                try:
                    self.assertTrue(ready.wait(10))
                    self.assertEqual(self.client.post(reverse("account_deactivate"), CONFIRM).status_code, 302)
                    self.assertEqual(admin_client.post(reverse("account_restore", args=[self.user.pk]), {"confirm": "on"}, follow=True).status_code, 200)
                finally:
                    resume.set()
                response = future.result(timeout=15)
        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertEqual(self.user.addresses.count(), 1)
