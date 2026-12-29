"""Regression tests for audit issue #26: custom user Django admin."""

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import ReadOnlyPasswordHashField
from urllib.parse import parse_qs, urlsplit
from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils.translation import override
from django.db import IntegrityError, transaction
from smtplib import SMTPException
from unittest.mock import patch
from electry_art.user_profiles.models import Address

User = get_user_model()

class LoginRedirectTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="login_redirect_test_user",
            email="login_redirect_test_user@example.com",
            password="TestPassword_2026!",
        )

    def test_login_url_setting_points_to_registered_route(self):
        self.assertEqual(str(settings.LOGIN_URL), reverse("account_login"))

    def test_anonymous_protected_view_redirects_to_login_with_next(self):
        target = reverse("account_details")
        response = self.client.get(target)
        self.assertEqual(response.status_code, 302)
        location = urlsplit(response["Location"])
        self.assertEqual(location.path, reverse("account_login"))
        self.assertEqual(parse_qs(location.query).get("next"), [target])

    def test_login_template_preserves_next_on_post(self):
        target = reverse("account_details")
        response = self.client.get(reverse("account_login"), {"next": target})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="next"')
        self.assertContains(response, f'value="{target}"')

    def test_successful_login_returns_to_original_page(self):
        target = reverse("account_details")
        response = self.client.post(reverse("account_login"), {
            "username": self.user.username,
            "password": "TestPassword_2026!",
            "next": target,
        })
        self.assertRedirects(response, target, fetch_redirect_response=False)

    def test_external_next_is_rejected(self):
        response = self.client.post(reverse("account_login"), {
            "username": self.user.username,
            "password": "TestPassword_2026!",
            "next": "https://attacker.example/steal",
        })
        self.assertRedirects(response, reverse("index"), fetch_redirect_response=False)

    def test_login_without_next_uses_default_redirect(self):
        response = self.client.post(reverse("account_login"), {
            "username": self.user.username,
            "password": "TestPassword_2026!",
        })
        self.assertRedirects(response, reverse("index"), fetch_redirect_response=False)

    def test_language_aware_login_urls(self):
        for language in ("en", "bg"):
            with self.subTest(language=language), override(language):
                target = reverse("account_details")
                login_url = reverse("account_login")
                self.assertTrue(login_url.startswith(f"/{language}/"))
                response = self.client.get(target)
                self.assertEqual(response.status_code, 302)
                location = urlsplit(response["Location"])
                self.assertEqual(location.path, login_url)
                self.assertEqual(parse_qs(location.query).get("next"), [target])


class UserProfileAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin_user = User.objects.create_superuser(
            username="issue26admin",
            email="issue26admin@example.com",
            password="AdminTestPassword_26!",
        )

    def setUp(self):
        self.client.force_login(self.admin_user)

    def test_custom_user_is_registered_with_user_admin(self):
        self.assertIn(User, admin.site._registry)
        self.assertIsInstance(admin.site._registry[User], UserAdmin)

    def test_admin_add_user_hashes_password(self):
        url = reverse(f"admin:{User._meta.app_label}_{User._meta.model_name}_add")
        response = self.client.post(url, {
            "username": "issue26newuser",
            "password1": "NewTestPassword_26!",
            "password2": "NewTestPassword_26!",
            "usable_password": "true",
            "_save": "Save",
        })
        if response.status_code != 302:
            self.fail(
                f"Admin add returned HTTP {response.status_code}; "
                f"form errors: {getattr(response.context.get('adminform', None), 'form', None).errors if response.context and response.context.get('adminform') else 'not available'}"
            )
        created = User.objects.get(username="issue26newuser")
        self.assertNotEqual(created.password, "NewTestPassword_26!")
        self.assertTrue(created.check_password("NewTestPassword_26!"))

    def test_admin_password_change_hashes_new_password(self):
        target = User.objects.create_user(
            username="issue26target",
            email="issue26target@example.com",
            password="OriginalTestPassword_26!",
        )

        old_hash = target.password

        change_url = reverse(
            f"admin:{User._meta.app_label}_{User._meta.model_name}_change",
            args=[target.pk],
        )

        url = change_url.replace(
            "/change/",
            "/password/",
        )

        response = self.client.post(url,{"password1": "UpdatedTestPassword_26!","password2": "UpdatedTestPassword_26!",},)

        self.assertEqual(response.status_code, 302)
        target.refresh_from_db()
        self.assertNotEqual(target.password, old_hash)
        self.assertTrue(target.check_password("UpdatedTestPassword_26!"))
        self.assertFalse(target.check_password("OriginalTestPassword_26!"))

    def test_admin_change_page_does_not_expose_raw_password_editor(self):
        target = User.objects.create_user(
            username="issue26existing",
            email="issue26existing@example.com",
            password="ExistingTestPassword_26!",
        )
        url = reverse(
            f"admin:{User._meta.app_label}_{User._meta.model_name}_change",
            args=[target.pk],
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        admin_form = response.context["adminform"].form
        self.assertIn("password", admin_form.fields)
        self.assertIsInstance(
            admin_form.fields["password"], ReadOnlyPasswordHashField
        )
        target.refresh_from_db()
        self.assertTrue(target.check_password("ExistingTestPassword_26!"))


class AddressIssue27Tests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='address27', email='address27@example.com', password='TestPassword27!'
        )
        self.client.force_login(self.user)
        self.payload = {
            'country': 'Bulgaria', 'town': 'Gabrovo',
            'address': 'Example Street 10', 'phone_num': '0888123456',
            'courier_company': '', 'courier_office': '',
        }

    def add(self, **overrides):
        return self.client.post(reverse('address_add'), {**self.payload, **overrides})

    def test_first_address_becomes_default_even_without_checkbox(self):
        self.assertEqual(self.add().status_code, 302)
        self.assertTrue(Address.objects.get(user=self.user).is_default)

    def test_later_address_does_not_change_default(self):
        self.add()
        first = Address.objects.get(user=self.user)
        self.add(address='Another Street 20')
        self.assertEqual(Address.objects.filter(user=self.user).count(), 2)
        self.assertEqual(list(Address.objects.filter(user=self.user, is_default=True)
                              .values_list('pk', flat=True)), [first.pk])

    def test_selecting_new_default_unsets_old(self):
        self.add()
        self.add(address='Another Street 20', is_default='on')
        self.assertEqual(Address.objects.filter(user=self.user, is_default=True).count(), 1)
        self.assertEqual(Address.objects.get(user=self.user, is_default=True).address,
                         'Another Street 20')

    def test_deleting_default_does_not_promote_other(self):
        self.add()
        first = Address.objects.get(user=self.user)
        self.add(address='Another Street 20')
        self.assertEqual(self.client.post(reverse('address delete', args=[first.pk])).status_code, 302)
        self.assertEqual(Address.objects.filter(user=self.user).count(), 1)
        self.assertFalse(Address.objects.filter(user=self.user, is_default=True).exists())

    def test_missing_delivery_destination_is_rejected(self):
        response = self.add(address='', courier_company='', courier_office='')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Address.objects.filter(user=self.user).exists())

    def test_courier_office_is_accepted(self):
        self.assertEqual(self.add(address='', courier_company='Econt',
                                  courier_office='Gabrovo Center').status_code, 302)
        self.assertEqual(Address.objects.filter(user=self.user).count(), 1)

    def test_incomplete_courier_pair_is_rejected(self):
        response = self.add(address='', courier_company='Econt', courier_office='')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Address.objects.filter(user=self.user).count(), 0)

    def test_database_rejects_two_defaults(self):
        Address.objects.create(user=self.user, is_default=True, **self.payload)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Address.objects.create(user=self.user, is_default=True,
                                       **{**self.payload, 'address': 'Another Street 20'})


class AccountRestoreIssue28Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user(username='staff28', email='staff28@example.com', password='Password28!', is_staff=True)
        cls.admin = User.objects.create_superuser(username='admin28', email='admin28@example.com', password='Password28!')
        cls.customer = User.objects.create_user(username='customer28', email='customer28@example.com', password='Password28!', is_active=False)
        cls.other = User.objects.create_user(username='other28', email='other28@example.com', password='Password28!')

    def setUp(self):
        self.search = reverse('user_email_search')
        self.restore = reverse('account_restore', args=[self.customer.pk])

    def test_staff_search_exact_case_insensitive(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.search, {'email': 'CUSTOMER28@example.com'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([r['account'].pk for r in response.context['results']], [self.customer.pk])

    def test_anonymous_denied(self):
        self.assertEqual(self.client.post(self.search, {'email': self.customer.email}).status_code, 302)
        self.assertEqual(self.client.post(self.restore, {'confirm': 'on'}).status_code, 302)

    def test_customer_denied(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(self.search, {'email': self.customer.email}).status_code, 403)
        self.assertEqual(self.client.post(self.restore, {'confirm': 'on'}).status_code, 403)

    def test_get_does_not_restore(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.restore).status_code, 200)
        self.customer.refresh_from_db()
        self.assertFalse(self.customer.is_active)

    def test_staff_restores_preserving_data(self):
        self.client.force_login(self.staff)
        old = self.customer.password
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(self.restore, {'confirm': 'on'}, follow=True).status_code, 200)
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.is_active)
        self.assertEqual(self.customer.password, old)
        self.assertEqual(self.customer.email, 'customer28@example.com')
        self.assertTrue(self.customer.check_password('Password28!'))

    def test_superuser_restores(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(self.restore, {'confirm': 'on'}, follow=True).status_code, 200)
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.is_active)

    def test_staff_cannot_restore_privileged_account(self):
        self.customer.is_staff = True
        self.customer.save(update_fields=['is_staff'])
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(self.restore, {'confirm': 'on'}).status_code, 404)

    def test_unusable_password_blocks_restore(self):
        self.customer.set_unusable_password()
        self.customer.save(update_fields=['password'])
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(self.restore, {'confirm': 'on'}).status_code, 403)
        self.customer.refresh_from_db()
        self.assertFalse(self.customer.is_active)

    def test_active_account_cannot_be_restored(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(reverse('account_restore', args=[self.other.pk]), {'confirm': 'on'}).status_code, 403)

    def test_csrf_required(self):
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff)
        self.assertEqual(client.post(self.restore, {'confirm': 'on'}).status_code, 403)


class AccountDeleteIssue28BTests(TestCase):
    def setUp(self):
        from electry_art.cart.models import Cart, CartItem
        from electry_art.orders.models import Order, OrderItem
        from electry_art.site_support.models import Inquiry
        self.user = User.objects.create_user(username='delete28b', email='delete28b@example.com', password='Password28B!', first_name='Ivan', last_name='Ivanov')
        self.address = Address.objects.create(user=self.user, country='Bulgaria', town='Gabrovo', address='Example Street 10', phone_num='0888123456')
        self.cart = Cart.objects.create(user=self.user)
        self.item = CartItem.objects.create(cart=self.cart, quantity=2)
        self.order = Order.objects.create(user=self.user, order_serial_number='TEST28B', full_name='Ivan Ivanov', address='Example Street 10', phone='0888123456', user_email=self.user.email, is_paid=True)
        self.order_item = OrderItem.objects.create(order=self.order, product_name='Icon', quantity=1, price='150.00')
        self.inquiry = Inquiry.objects.create(email=self.user.email, message='Support request')
        self.url = reverse('account_delete')
        self.client.force_login(self.user)
        self.payload = {'password': 'Password28B!', 'confirm': 'on'}

    def test_delete_preserves_orders_and_inquiries(self):
        from electry_art.cart.models import Cart, CartItem
        from electry_art.orders.models import Order, OrderItem
        from electry_art.site_support.models import Inquiry
        before = Order.objects.filter(pk=self.order.pk).values().get()
        item_before = OrderItem.objects.filter(pk=self.order_item.pk).values().get()
        inquiry_before = Inquiry.objects.filter(pk=self.inquiry.pk).values().get()
        self.assertRedirects(self.client.post(self.url, self.payload), reverse('index'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertFalse(self.user.has_usable_password())
        self.assertIsNotNone(self.user.deleted_at)
        self.assertIsNone(self.user.first_name)
        self.assertIsNone(self.user.last_name)
        self.assertTrue(self.user.email.endswith('@deleted.invalid'))
        self.assertFalse(Address.objects.filter(user=self.user).exists())
        self.assertFalse(Cart.objects.filter(pk=self.cart.pk).exists())
        self.assertFalse(CartItem.objects.filter(pk=self.item.pk).exists())
        self.assertEqual(Order.objects.filter(pk=self.order.pk).values().get(), before)
        self.assertEqual(OrderItem.objects.filter(pk=self.order_item.pk).values().get(), item_before)
        self.assertEqual(Inquiry.objects.filter(pk=self.inquiry.pk).values().get(), inquiry_before)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_get_does_not_delete(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_wrong_password(self):
        self.assertEqual(self.client.post(self.url, {**self.payload, 'password': 'wrong'}).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_confirmation_required(self):
        self.assertEqual(self.client.post(self.url, {'password': self.payload['password']}).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_anonymous_denied(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 302)

    def test_csrf_required(self):
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url, self.payload).status_code, 403)

    def test_deleted_account_cannot_be_restored(self):
        self.client.post(self.url, self.payload)
        admin_user = User.objects.create_superuser(username='admin28b', email='admin28b@example.com', password='AdminPassword28B!')
        self.client.force_login(admin_user)
        self.assertEqual(self.client.post(reverse('account_restore', args=[self.user.pk]), {'confirm': 'on'}).status_code, 403)
        response = self.client.post(reverse('user_email_search'), {'email': 'delete28b@example.com'})
        self.assertEqual(response.context['results'], [])

    def test_old_email_can_be_reused_without_old_orders(self):
        self.client.post(self.url, self.payload)
        new = User.objects.create_user(username='delete28b', email='delete28b@example.com', password='NewPassword28B!')
        self.assertNotEqual(new.pk, self.user.pk)
        self.assertFalse(new.orders.exists())

    def test_transaction_rolls_back(self):
        from unittest.mock import patch
        with patch('electry_art.user_profiles.views.Cart.objects.filter', side_effect=RuntimeError('test failure')):
            with self.assertRaises(RuntimeError):
                self.client.post(self.url, self.payload)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertIsNone(self.user.deleted_at)
        self.assertTrue(Address.objects.filter(pk=self.address.pk).exists())

    def test_privileged_account_denied(self):
        self.user.is_staff = True
        self.user.save(update_fields=['is_staff'])
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 403)


class WelcomeEmailIssue33Tests(TestCase):

    def setUp(self):
        self.url = reverse("account_register")
        self.payload = {
            "username": "issue33customer",
            "email": "issue33@example.com",
            "first_name": "Ivan",
            "last_name": "Ivanov",
            "password1": "StrongPassword_33!",
            "password2": "StrongPassword_33!",
        }

    def assert_registration_successful(self, response):
        self.assertRedirects(
            response,
            reverse("index"),
            fetch_redirect_response=False,
        )

        user = User.objects.get(
            username=self.payload["username"]
        )

        self.assertTrue(user.is_active)
        self.assertTrue(
            user.check_password(self.payload["password1"])
        )

        self.assertEqual(
            self.client.session.get("_auth_user_id"),
            str(user.pk),
        )

        self.assertEqual(
            User.objects.filter(
                email=self.payload["email"]
            ).count(),
            1,
        )

    @patch(
        "electry_art.user_profiles.receivers.send_mail",
        return_value=1,
    )
    def test_registration_with_successful_email(self, mock_send):
        with self.assertLogs(
            "electryart.user_profiles", level="INFO"
        ) as logs:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    self.url, self.payload
                )

        self.assert_registration_successful(response)
        mock_send.assert_called_once()

        self.assertEqual(
            mock_send.call_args.kwargs["recipient_list"],
            [self.payload["email"]],
        )

        self.assertTrue(
            any("WELCOME_EMAIL_SENT" in log for log in logs.output)
        )

    @patch(
        "electry_art.user_profiles.receivers.send_mail",
        side_effect=SMTPException("Simulated SMTP failure"),
    )
    def test_registration_survives_smtp_failure(self, mock_send):
        with self.assertLogs(
            "electryart.errors", level="ERROR"
        ) as logs:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    self.url, self.payload
                )

        self.assert_registration_successful(response)
        mock_send.assert_called_once()

        self.assertTrue(
            any("WELCOME_EMAIL_FAILED" in log for log in logs.output)
        )

    @patch(
        "electry_art.user_profiles.receivers.send_mail",
        side_effect=TimeoutError("Simulated SMTP timeout"),
    )
    def test_registration_survives_timeout(self, mock_send):
        with self.assertLogs(
            "electryart.errors", level="ERROR"
        ):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    self.url, self.payload
                )

        self.assert_registration_successful(response)
        mock_send.assert_called_once()

    @patch(
        "electry_art.user_profiles.receivers.send_mail",
        return_value=0,
    )
    def test_registration_survives_zero_sent_emails(self, mock_send):
        with self.assertLogs(
            "electryart.errors", level="ERROR"
        ) as logs:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    self.url, self.payload
                )

        self.assert_registration_successful(response)
        mock_send.assert_called_once()

        self.assertTrue(
            any("reason=no_message_sent" in log for log in logs.output)
        )

    @patch("electry_art.user_profiles.receivers.send_mail")
    def test_invalid_registration_does_not_send_email(self, mock_send):
        self.payload["password2"] = "DifferentPassword_33!"

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                self.url, self.payload
            )

        self.assertEqual(response.status_code, 200)

        self.assertFalse(
            User.objects.filter(
                username=self.payload["username"]
            ).exists()
        )

        self.assertNotIn("_auth_user_id", self.client.session)
        mock_send.assert_not_called()

class SuperuserPanelEmailIssue34Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(username="panel34admin", email="panel34admin@example.com", password="TestPassword34!")
        cls.staff = User.objects.create_user(username="panel34staff", email="panel34staff@example.com", is_staff=True)

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse("superuser_panel")

    def create_task(self, status, **kwargs):
        from electry_art.orders.models import Order, OrderEmailOutbox, OrderEmailStatus
        from django.utils import timezone
        order = Order.objects.create(order_serial_number=f"PANEL34-{Order.objects.count()}", full_name="Customer", address="Gabrovo", phone="0888000000", is_paid=True)
        return OrderEmailOutbox.objects.create(order=order, recipient="buyer@example.com", subject="Subject", message="Message", status=status, sent_at=timezone.now() if status == OrderEmailStatus.SENT else None, **kwargs)

    def test_no_warning_without_failed_tasks(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["failed_email_count"], 0)
        self.assertNotContains(response, 'class="failed-email-alert"')

    def test_warning_counts_only_unresolved_failed_tasks(self):
        from electry_art.orders.models import OrderEmailStatus
        from django.utils import timezone
        for status in OrderEmailStatus.values:
            self.create_task(status)
        self.create_task(OrderEmailStatus.FAILED)
        self.create_task(OrderEmailStatus.FAILED, manually_sent_at=timezone.now(), manually_sent_by=self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.context["failed_email_count"], 2)
        self.assertContains(response, 'class="failed-email-alert"')
        self.assertContains(response, reverse("failed_order_emails"))
        self.assertIn("no-store", response["Cache-Control"])

    def test_warning_disappears_after_confirmation(self):
        from electry_art.orders.models import OrderEmailStatus
        task = self.create_task(OrderEmailStatus.FAILED)
        self.assertEqual(self.client.get(self.url).context["failed_email_count"], 1)
        self.assertEqual(self.client.post(reverse("mark_order_email_manually_sent", args=[task.pk])).status_code, 302)
        response = self.client.get(self.url)
        self.assertEqual(response.context["failed_email_count"], 0)
        self.assertNotContains(response, 'class="failed-email-alert"')

    def test_staff_cannot_access_panel(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)


class WelcomeEmailURLIssue35ATests(TestCase):
    @patch("electry_art.user_profiles.receivers.send_mail", return_value=1)
    def test_welcome_email_uses_configured_origin(self, mock_send):
        from django.test import override_settings
        from electry_art.user_profiles.receivers import send_welcome_email
        user = User(username="issue35buyer", email="buyer@example.com")
        with override_settings(SITE_BASE_URL="https://shop.example.com"):
            send_welcome_email(sender=self.__class__, user=user)
        mock_send.assert_called_once()
        message = mock_send.call_args.kwargs["message"]
        self.assertIn("https://shop.example.com", message)
        self.assertNotIn("127.0.0.1", message)


class WelcomeEmailLanguageIssue35BTests(TestCase):
    def setUp(self):
        self.payload = {
            "username": "issue35bcustomer",
            "email": "issue35b@example.com",
            "first_name": "Ivan",
            "last_name": "Ivanov",
            "password1": "StrongPassword_35B!",
            "password2": "StrongPassword_35B!",
        }

    def assert_email_language(self, mock_send, language):
        mock_send.assert_called_once()
        email = mock_send.call_args.kwargs
        self.assertEqual(email["recipient_list"], [self.payload["email"]])
        if language == "bg":
            self.assertEqual(email["subject"], "Добре дошли в ElectryArt 🎉")
            self.assertIn("Здравейте, Ivan,", email["message"])
            self.assertIn("Вашият акаунт беше създаден успешно.", email["message"])
            self.assertNotIn("Your account has been created", email["message"])
        else:
            self.assertEqual(email["subject"], "Welcome to ElectryArt 🎉")
            self.assertIn("Hello, Ivan,", email["message"])
            self.assertIn("Your account has been created successfully.", email["message"])
            self.assertNotIn("Вашият акаунт", email["message"])
        self.assertIn(f"https://shop.example.com/{language}/", email["message"])
        self.assertNotIn("127.0.0.1", email["message"])

    def register_and_check(self, language, mock_send):
        from django.test import override_settings
        from django.utils.translation import get_language
        other = "en" if language == "bg" else "bg"
        with override_settings(SITE_BASE_URL="https://shop.example.com"):
            with override(language):
                url = reverse("account_register")
                target = reverse("index")
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.client.post(url, self.payload)
            self.assertRedirects(response, target, fetch_redirect_response=False)
            mock_send.assert_not_called()
            self.assertTrue(callbacks)
            with override(other):
                for callback in callbacks:
                    callback()
                self.assertEqual(get_language(), other)
            self.assert_email_language(mock_send, language)
        user = User.objects.get(email=self.payload["email"])
        self.assertEqual(self.client.session.get("_auth_user_id"), str(user.pk))

    @patch("electry_art.user_profiles.receivers.send_mail", return_value=1)
    def test_bulgarian_registration_survives_language_change_before_commit(self, mock_send):
        self.register_and_check("bg", mock_send)

    @patch("electry_art.user_profiles.receivers.send_mail", return_value=1)
    def test_english_registration_survives_language_change_before_commit(self, mock_send):
        self.register_and_check("en", mock_send)

    @patch("electry_art.user_profiles.receivers.send_mail", return_value=1)
    def test_missing_or_unsupported_language_uses_default(self, mock_send):
        from django.test import override_settings
        from electry_art.user_profiles.receivers import send_welcome_email
        user = User(username="issue35bcustomer", first_name="Ivan", email=self.payload["email"])
        with override_settings(SITE_BASE_URL="https://shop.example.com", LANGUAGE_CODE="en"):
            with override("bg"):
                for language in (None, "unsupported"):
                    with self.subTest(language=language):
                        mock_send.reset_mock()
                        send_welcome_email(sender=self.__class__, user=user, language=language)
                        self.assert_email_language(mock_send, "en")

    @patch("electry_art.user_profiles.receivers.send_mail", return_value=1)
    def test_missing_first_name_uses_username(self, mock_send):
        from electry_art.user_profiles.receivers import send_welcome_email
        user = User(username="issue35bcustomer", email=self.payload["email"])
        for language, greeting in (("bg", "Здравейте"), ("en", "Hello")):
            with self.subTest(language=language):
                mock_send.reset_mock()
                send_welcome_email(sender=self.__class__, user=user, language=language)
                mock_send.assert_called_once()
                self.assertIn(f"{greeting}, {user.username},", mock_send.call_args.kwargs["message"])

    @patch("electry_art.user_profiles.receivers.send_mail")
    @patch("electry_art.user_profiles.receivers.reverse", side_effect=RuntimeError("URL error"))
    def test_url_rendering_failure_does_not_interrupt_registration(self, mock_reverse, mock_send):
        with override("en"):
            url = reverse("account_register")
            target = reverse("index")
            with self.assertLogs("electryart.errors", level="ERROR") as logs:
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(url, self.payload)
        self.assertRedirects(response, target, fetch_redirect_response=False)
        user = User.objects.get(email=self.payload["email"])
        self.assertEqual(self.client.session.get("_auth_user_id"), str(user.pk))
        mock_reverse.assert_called_once_with("index")
        mock_send.assert_not_called()
        self.assertTrue(any("WELCOME_EMAIL_FAILED" in line for line in logs.output))
