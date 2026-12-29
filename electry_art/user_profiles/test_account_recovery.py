"""Issue #40 I.2: private account searches and confirmed account restoration."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from electry_art.user_profiles.models import Address
from electry_art.cart.models import Cart, CartItem
from electry_art.orders.models import Order, OrderItem
from electry_art.products.models import Like, Product, ProductColor, ProductMaterial, ProductType

User = get_user_model()
CONFIRM = {"confirm": "on"}
PASSWORD = "Recovery-test-password-2026!"
AUDIT = "electry_art.user_profiles.views.audit_logger.info"


class AccountRecoveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            username="recovery_admin", email="recovery-admin@example.com", password=PASSWORD,
        )
        cls.staff = User.objects.create_user(
            username="recovery_staff", email="recovery-staff@example.com", is_staff=True, password=PASSWORD,
        )
        cls.customer = User.objects.create_user(
            username="recovery_customer", email="recovery-customer@example.com",
            password=PASSWORD, is_active=False,
        )
        cls.active = User.objects.create_user(
            username="recovery_active", email="recovery-active@example.com", password=PASSWORD,
        )
        cls.privileged = User.objects.create_user(
            username="recovery_privileged", email="recovery-privileged@example.com",
            is_staff=True, is_active=False, password=PASSWORD,
        )
        cls.deleted = User.objects.create_user(
            username="deleted_recovery", email="deleted_recovery@deleted.invalid",
            is_active=False, deleted_at=timezone.now(),
        )
        cls.unusable = User.objects.create_user(
            username="recovery_unusable", email="recovery-unusable@example.com", is_active=False,
        )
        # Legacy anonymized record without deleted_at must not be exposed or restored either.
        cls.legacy = User.objects.create_user(
            username="deleted_legacy", email="deleted_legacy@DELETED.INVALID",
            is_active=False, password=PASSWORD,
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def search(self, email):
        return self.client.post(reverse("user_email_search"), {"email": email})

    def restore_url(self, user=None):
        return reverse("account_restore", args=[(user or self.customer).pk])

    def test_initial_get_ignores_url_email_and_has_no_results(self):
        with patch(AUDIT) as log:
            response = self.client.get(reverse("user_email_search"), {"email": self.customer.email})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["searched"])
        self.assertEqual(response.context["results"], [])
        self.assertNotContains(response, self.customer.email)
        self.assertIn("no-store", response.headers["Cache-Control"])
        log.assert_not_called()

    def test_exact_case_insensitive_search_audits_only_matching_id(self):
        with patch(AUDIT) as log:
            response = self.search(self.customer.email.upper())
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["searched"])
        self.assertEqual([r["account"].pk for r in response.context["results"]], [self.customer.pk])
        self.assertContains(response, self.restore_url())
        self.assertContains(response, "recovery-status-inactive")
        self.assertIn("no-store", response.headers["Cache-Control"])
        log.assert_called_once_with(
            "USER_SEARCH_MATCH actor_id=%s target_user_id=%s ip=%s",
            self.admin.pk, self.customer.pk, "127.0.0.1",
        )

    def test_no_match_does_not_audit(self):
        for email in ("customer@example.com", "recovery@example.com"):
            with self.subTest(email=email), patch(AUDIT) as log:
                response = self.search(email)
                self.assertEqual(response.context["results"], [])
                self.assertTrue(response.context["searched"])
                self.assertContains(response, "No matching accounts.")
                log.assert_not_called()

    def test_invalid_or_empty_input_does_not_audit(self):
        for email in ("", "not-an-email", "x" * 255 + "@example.com"):
            with self.subTest(email=email), patch(AUDIT) as log:
                response = self.search(email)
                self.assertFalse(response.context["searched"])
                self.assertIn("email", response.context["form"].errors)
                self.assertNotContains(response, "No matching accounts.")
                log.assert_not_called()

    def test_active_result_has_no_restore_link_but_is_audited(self):
        with patch(AUDIT) as log:
            response = self.search(self.active.email)
        self.assertContains(response, "recovery-status-active")
        self.assertNotContains(response, self.restore_url(self.active))
        log.assert_called_once_with(
            "USER_SEARCH_MATCH actor_id=%s target_user_id=%s ip=%s",
            self.admin.pk, self.active.pk, "127.0.0.1",
        )

    def test_unusable_password_result_is_unavailable(self):
        response = self.search(self.unusable.email)
        self.assertContains(response, "recovery-status-unavailable")
        self.assertContains(response, "Account cannot be restored.")
        self.assertNotContains(response, self.restore_url(self.unusable))

    def test_deleted_and_legacy_anonymized_records_are_hidden(self):
        # Also cover a deleted_at marker with an ordinary email to verify both guards.
        anonymized_email = self.deleted.email
        with patch(AUDIT) as log:
            response = self.search(anonymized_email)
            self.assertEqual(response.context["results"], [])
            log.assert_not_called()
        User.objects.filter(pk=self.deleted.pk).update(email="deleted-record@example.com")
        self.deleted.refresh_from_db()
        for email in (self.deleted.email, self.legacy.email, "original@example.com"):
            with self.subTest(email=email), patch(AUDIT) as log:
                response = self.search(email)
                self.assertEqual(response.context["results"], [])
                self.assertNotContains(response, self.restore_url(self.deleted))
                self.assertNotContains(response, self.restore_url(self.legacy))
                log.assert_not_called()

    def test_reused_email_only_finds_new_account(self):
        # Deleted tombstone remains separate from a freshly registered customer.
        new = User.objects.create_user(
            username="recovery_new", email="original@example.com", password=PASSWORD,
        )
        with patch(AUDIT) as log:
            response = self.search(new.email)
        self.assertEqual([r["account"].pk for r in response.context["results"]], [new.pk])
        log.assert_called_once_with(
            "USER_SEARCH_MATCH actor_id=%s target_user_id=%s ip=%s",
            self.admin.pk, new.pk, "127.0.0.1",
        )

    def test_several_case_insensitive_matches_audit_each_returned_id(self):
        # Model DB uniqueness is case-sensitive; legacy records may collide by case.
        second = User.objects.create_user(
            username="recovery_duplicate", email=self.customer.email.replace("recovery", "RECOVERY"),
            password=PASSWORD,
        )
        with patch(AUDIT) as log:
            response = self.search(self.customer.email)
        self.assertEqual([r["account"].pk for r in response.context["results"]], [self.customer.pk, second.pk])
        self.assertEqual(log.call_count, 2)
        self.assertEqual([call.args[2] for call in log.call_args_list], [self.customer.pk, second.pk])

    def test_staff_cannot_search_or_restore_privileged_accounts(self):
        self.client.force_login(self.staff)
        with patch(AUDIT) as log:
            response = self.search(self.privileged.email)
        self.assertEqual(response.context["results"], [])
        log.assert_not_called()
        self.assertEqual(self.client.get(self.restore_url(self.privileged)).status_code, 404)
        self.assertEqual(self.client.post(self.restore_url(self.privileged), CONFIRM).status_code, 404)
        self.assertNotContains(response, reverse("superuser_panel"))

    def test_superuser_can_search_and_restore_privileged_accounts(self):
        response = self.search(self.privileged.email)
        self.assertContains(response, self.restore_url(self.privileged))
        response = self.client.post(self.restore_url(self.privileged), CONFIRM, follow=True)
        self.assertTrue(response.context["restored"])
        self.privileged.refresh_from_db()
        self.assertTrue(self.privileged.is_active)
        self.assertTrue(self.privileged.is_staff)

    def test_ordinary_customer_cannot_search_or_restore(self):
        self.client.force_login(self.active)
        self.assertEqual(self.client.get(reverse("user_email_search")).status_code, 403)
        self.assertEqual(self.search(self.customer.email).status_code, 403)
        self.assertEqual(self.client.get(self.restore_url()).status_code, 403)
        self.assertEqual(self.client.post(self.restore_url(), CONFIRM).status_code, 403)

    def test_confirmation_get_is_read_only_and_has_checkbox(self):
        with patch(AUDIT) as log:
            response = self.client.get(self.restore_url())
        self.assertContains(response, 'type="checkbox"')
        self.assertTrue(response.context["form"].fields["confirm"].required)
        self.assertContains(response, reverse("user_email_search"))
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.customer.refresh_from_db()
        self.assertFalse(self.customer.is_active)
        log.assert_not_called()

    def test_restore_rejects_missing_or_nonaffirmative_confirmation(self):
        for payload in ({}, {"confirm": ""}, {"confirm": "false"}, {"confirm": "0"},
                        {"confirm": "off"}, {"confirm": "anything"}):
            with self.subTest(payload=payload), patch(AUDIT) as log:
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(self.restore_url(), payload)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["restored"])
                self.assertEqual(response.context["form"].errors.as_data()["confirm"][0].code, "required")
                self.assertNotContains(response, "Account restored successfully.")
                self.customer.refresh_from_db()
                self.assertFalse(self.customer.is_active)
                log.assert_not_called()

    def test_direct_restore_of_unavailable_accounts_is_forbidden(self):
        for user in (self.deleted, self.legacy, self.unusable, self.active):
            with self.subTest(user=user.username), patch(AUDIT) as log:
                self.assertEqual(self.client.get(self.restore_url(user)).status_code, 403)
                self.assertEqual(self.client.post(self.restore_url(user), CONFIRM).status_code, 403)
                log.assert_not_called()

    def test_csrf_required_for_both_posts(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff)
        self.assertEqual(client.post(reverse("user_email_search"), {"email": self.customer.email}).status_code, 403)
        self.assertEqual(client.post(self.restore_url(), CONFIRM).status_code, 403)
        confirmation = client.get(self.restore_url())
        self.assertEqual(confirmation.status_code, 200)
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(self.restore_url(), CONFIRM, HTTP_X_CSRFTOKEN=token, follow=True)
        self.assertTrue(response.context["restored"])

    def test_restore_preserves_all_related_data_and_audits_once_after_commit(self):
        customer = self.customer
        product = Product.objects.create(
            name_en="Recovery product", name_bg="Продукт", serial_number="RECOVERY-PROD",
            type=ProductType.objects.create(name="Recovery Type"),
            material=ProductMaterial.objects.create(name="Recovery Wood"),
            color=ProductColor.objects.create(name="Recovery Brown"),
            size="100x100", weight="1.000", price="10.00", product_image="tests/recovery.png",
        )
        address = Address.objects.create(
            user=customer, country="Bulgaria", town="Gabrovo", address="Example Street 10",
            phone_num="+359 88 123 4567", is_default=True,
        )
        cart = Cart.objects.create(user=customer)
        cart_item = CartItem.objects.create(cart=cart, product=product, quantity=2)
        like = Like.objects.create(user=customer, product=product)
        order = Order.objects.create(
            user=customer, order_serial_number="RECOVERY-ORDER", full_name="Test Customer",
            address="Example Street 10", phone="+359 88 123 4567", user_email=customer.email,
        )
        item = OrderItem.objects.create(
            order=order, product=product, product_name=product.name, quantity=2, price="10.00",
        )
        objects = (address, cart, cart_item, like, order, item)
        before = [type(obj).objects.filter(pk=obj.pk).values().get() for obj in objects]
        old_user = User.objects.filter(pk=customer.pk).values().get()
        self.client.force_login(self.staff)
        with patch(AUDIT) as log:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(self.restore_url(), CONFIRM, follow=True)
                log.assert_not_called()
            self.assertContains(response, "Account restored successfully.")
            self.assertContains(response, "recovery-success")
            self.assertNotContains(response, 'type="checkbox"')
            self.assertIn("no-store", response.headers["Cache-Control"])
            log.assert_called_once_with(
                "ACCOUNT_RESTORED actor_id=%s target_user_id=%s ip=%s",
                self.staff.pk, customer.pk, "127.0.0.1",
            )
            self.assertEqual(self.client.post(self.restore_url(), CONFIRM).status_code, 403)
            self.assertEqual(log.call_count, 1)
        self.assertEqual(User.objects.filter(pk=customer.pk).values().get(), {**old_user, "is_active": True})
        self.assertEqual([type(obj).objects.filter(pk=obj.pk).values().get() for obj in objects], before)

    def test_search_and_restore_localized_with_superuser_breadcrumbs(self):
        for language, search_title, restore_title, confirm_label, status_label in (
            ("en", "Search users by email", "Restore account",
             "I confirm that I have verified the customer", "Deactivated"),
            ("bg", "Търсене на потребители по имейл", "Възстановяване на акаунт",
             "Потвърждавам, че съм проверил самоличността на потребителя.", "Деактивиран"),
        ):
            with self.subTest(language=language), override(language):
                response = self.search(self.customer.email)
                self.assertContains(response, search_title)
                self.assertContains(response, status_label)
                self.assertEqual(len(response.context["breadcrumbs"]), 3)
                self.assertEqual(response.context["breadcrumbs"][1]["url"], reverse("superuser_panel"))
                self.assertEqual(str(response.context["breadcrumbs"][-1]["title"]), search_title)
                response = self.client.get(self.restore_url())
                self.assertContains(response, restore_title)
                self.assertContains(response, confirm_label)
                self.assertEqual(len(response.context["breadcrumbs"]), 4)
                self.assertEqual(response.context["breadcrumbs"][-2]["url"], reverse("user_email_search"))
                self.assertEqual(str(response.context["breadcrumbs"][-1]["title"]), restore_title)

    def test_staff_breadcrumbs_do_not_link_to_forbidden_panel(self):
        self.client.force_login(self.staff)
        search = self.client.get(reverse("user_email_search"))
        restore = self.client.get(self.restore_url())
        self.assertEqual(len(search.context["breadcrumbs"]), 2)
        self.assertEqual(len(restore.context["breadcrumbs"]), 3)
        self.assertNotContains(search, reverse("superuser_panel"))
        self.assertNotContains(restore, reverse("superuser_panel"))

    def test_bulgarian_invalid_confirmation_and_success_message(self):
        with override("bg"):
            response = self.client.post(self.restore_url(), {})
            self.assertContains(response, "Моля, потвърдете това действие.")
            response = self.client.post(self.restore_url(), CONFIRM, follow=True)
            self.assertContains(response, "Акаунтът е възстановен успешно.")


    def complete_url(self, user=None):
        return reverse("account_restore_complete", args=[(user or self.customer).pk])

    def test_restore_success_survives_reload_and_real_language_switcher(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        with override("en"):
            restore_url = self.restore_url()
            english_url = self.complete_url()
        with override("bg"):
            bulgarian_url = self.complete_url()

        response = client.get(restore_url)
        self.assertContains(response, 'type="checkbox"')
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        with patch(AUDIT) as log:
            with self.captureOnCommitCallbacks(execute=True):
                response = client.post(restore_url, CONFIRM, HTTP_X_CSRFTOKEN=token)
                self.assertRedirects(response, english_url, fetch_redirect_response=False)
                self.assertIn("no-store", response.headers["Cache-Control"])
                log.assert_not_called()
            log.assert_called_once_with(
                "ACCOUNT_RESTORED actor_id=%s target_user_id=%s ip=%s",
                self.admin.pk, self.customer.pk, "127.0.0.1",
            )
            for _ in range(2):
                response = client.get(english_url)
                self.assertContains(response, "Account restored successfully.")
                self.assertNotContains(response, 'type="checkbox"')
                self.assertContains(response, f'value="{english_url}"')
                self.assertIn("no-store", response.headers["Cache-Control"])

            for language, old_url, new_url, text in (
                ("bg", english_url, bulgarian_url, "Акаунтът е възстановен успешно."),
                ("en", bulgarian_url, english_url, "Account restored successfully."),
            ):
                with self.subTest(language=language):
                    response = client.post(
                        reverse("set_language"), {"language": language, "next": old_url},
                        HTTP_X_CSRFTOKEN=token, follow=True,
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.redirect_chain[-1][0], new_url)
                    self.assertContains(response, text)
                    self.assertNotContains(response, 'type="checkbox"')
                    self.assertIn("no-store", response.headers["Cache-Control"])
                    response = client.get(new_url)
                    self.assertContains(response, text)

            self.assertEqual(client.post(english_url, CONFIRM, HTTP_X_CSRFTOKEN=token).status_code, 405)
            self.assertEqual(client.post(restore_url, CONFIRM, HTTP_X_CSRFTOKEN=token).status_code, 403)
            log.assert_called_once()

        self.customer.refresh_from_db()
        self.assertTrue(self.customer.is_active)

    def test_completion_cannot_be_faked_by_requesting_url(self):
        for user in (self.customer, self.active, self.deleted):
            with self.subTest(user=user.username), patch(AUDIT) as log:
                response = self.client.get(self.complete_url(user))
                self.assertRedirects(response, reverse("user_email_search"), fetch_redirect_response=False)
                self.assertIn("no-store", response.headers["Cache-Control"])
                response = self.client.post(self.complete_url(user), CONFIRM)
                self.assertEqual(response.status_code, 405)
                log.assert_not_called()
        self.customer.refresh_from_db()
        self.assertFalse(self.customer.is_active)
        # Missing confirmation must not create evidence of a successful restore.
        self.client.post(self.restore_url(), {})
        self.assertRedirects(self.client.get(self.complete_url()), reverse("user_email_search"),
                             fetch_redirect_response=False)

    def test_completion_is_limited_to_restoring_session_and_target(self):
        response = self.client.post(self.restore_url(), CONFIRM)
        self.assertRedirects(response, self.complete_url(), fetch_redirect_response=False)
        self.assertContains(self.client.get(self.complete_url()), "Account restored successfully.")
        self.assertRedirects(self.client.get(self.complete_url(self.active)), reverse("user_email_search"),
                             fetch_redirect_response=False)
        for actor in (self.admin, self.staff):
            with self.subTest(actor=actor.username):
                other_session = Client()
                other_session.force_login(actor)
                self.assertRedirects(other_session.get(self.complete_url()), reverse("user_email_search"),
                                     fetch_redirect_response=False)
        self.client.logout()
        response = self.client.get(self.complete_url())
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("account_login")))
        self.client.force_login(self.active)
        self.assertEqual(self.client.get(self.complete_url()).status_code, 403)

    def test_previous_completion_does_not_replace_current_result(self):
        self.client.post(self.restore_url(), CONFIRM)
        self.client.post(self.restore_url(self.privileged), CONFIRM)
        self.assertRedirects(self.client.get(self.complete_url()), reverse("user_email_search"),
                             fetch_redirect_response=False)
        response = self.client.get(self.complete_url(self.privileged))
        self.assertContains(response, "Account restored successfully.")
        self.assertContains(response, self.privileged.email)
        self.assertNotContains(response, self.customer.email)

    def test_completion_rechecks_target_state(self):
        self.client.post(self.restore_url(), CONFIRM)
        User.objects.filter(pk=self.customer.pk).update(is_active=False)
        self.assertRedirects(self.client.get(self.complete_url()), reverse("user_email_search"),
                             fetch_redirect_response=False)
        User.objects.filter(pk=self.customer.pk).update(is_active=True)
        self.customer.refresh_from_db()
        self.customer.set_unusable_password()
        self.customer.save(update_fields=["password"])
        self.assertRedirects(self.client.get(self.complete_url()), reverse("user_email_search"),
                             fetch_redirect_response=False)
        User.objects.filter(pk=self.customer.pk).update(is_active=False, deleted_at=timezone.now())
        self.assertRedirects(self.client.get(self.complete_url()), reverse("user_email_search"),
                             fetch_redirect_response=False)

    def test_completion_rechecks_staff_target_permissions(self):
        self.client.force_login(self.staff)
        self.client.post(self.restore_url(), CONFIRM)
        self.assertContains(self.client.get(self.complete_url()), "Account restored successfully.")
        User.objects.filter(pk=self.customer.pk).update(is_staff=True)
        self.assertRedirects(self.client.get(self.complete_url()), reverse("user_email_search"),
                             fetch_redirect_response=False)


class ConcurrentAccountRestoreTests(TransactionTestCase):
    def test_two_confirmations_restore_and_log_only_once(self):
        staff = [
            User.objects.create_user(
                username=f"recovery_staff_{index}", email=f"staff-{index}@example.com",
                password=PASSWORD, is_staff=True,
            ) for index in range(2)
        ]
        target = User.objects.create_user(
            username="recovery_race", email="race@example.com", password=PASSWORD, is_active=False,
        )
        clients = [Client(), Client()]
        for client, actor in zip(clients, staff):
            client.force_login(actor)
        url = reverse("account_restore", args=[target.pk])
        barrier = Barrier(2)

        def restore(client):
            try:
                barrier.wait(timeout=10)
                return client.post(url, CONFIRM).status_code
            finally:
                connection.close()

        with patch(AUDIT) as log:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(restore, clients))
        self.assertEqual(sorted(results), [302, 403])
        target.refresh_from_db()
        self.assertTrue(target.is_active)
        log.assert_called_once()
        self.assertEqual(log.call_args.args[0], "ACCOUNT_RESTORED actor_id=%s target_user_id=%s ip=%s")
        self.assertIn(log.call_args.args[1], [actor.pk for actor in staff])
        self.assertEqual(log.call_args.args[2], target.pk)
