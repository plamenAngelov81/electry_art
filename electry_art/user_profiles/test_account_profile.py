"""Issue #40 H.2: profile details, editing and email-change authorization."""

from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model, SESSION_KEY
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.translation import override

from electry_art.user_profiles.forms import AccountEditForm
from electry_art.user_profiles.models import Address


User = get_user_model()
PASSWORD = 'A!43-Oak-and-Moon-92'


class AccountProfileTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username='profile_customer',
            email='profile@example.com',
            password=PASSWORD,
            first_name='Peter',
            last_name='Smith',
        )
        cls.other = User.objects.create_user(
            username='other_customer',
            email='Other.Customer@example.com',
            password=PASSWORD,
            first_name='Other',
            last_name='Person',
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.payload = {
            'email': self.user.email,
            'first_name': 'Peter',
            'last_name': 'Smith',
            'current_password': '',
        }

    def assert_rejected(self, data, field, code):
        before = User.objects.values(
            'username', 'email', 'first_name', 'last_name', 'password',
            'is_active', 'is_staff', 'is_superuser',
        ).get(pk=self.user.pk)
        response = self.client.post(reverse('account_edit'), data, secure=True)
        self.assertEqual(response.status_code, 200)
        errors = response.context['form'].errors.as_data()
        self.assertIn(field, errors)
        self.assertEqual(errors[field][0].code, code)
        after = User.objects.values(*before.keys()).get(pk=self.user.pk)
        self.assertEqual(after, before)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))
        return response

    def test_guest_requires_login_for_both_views_and_edit_post(self):
        self.client.logout()
        for language in ('en', 'bg'):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                for route, method in (
                    ('account_details', 'get'),
                    ('account_edit', 'get'),
                    ('account_edit', 'post'),
                ):
                    with self.subTest(route=route, method=method):
                        target = reverse(route)
                        request = getattr(self.client, method)
                        response = request(target, self.payload if method == 'post' else {}, secure=True)
                        self.assertEqual(response.status_code, 302)
                        location = urlsplit(response['Location'])
                        self.assertEqual(location.path, reverse('account_login'))
                        self.assertEqual(parse_qs(location.query).get('next'), [target])

    def test_details_show_only_own_profile_and_addresses(self):
        address = Address.objects.create(
            user=self.user, country='Bulgaria', town='Gabrovo',
            address='Own delivery street 123', phone_num='0888123456', is_default=True,
        )
        Address.objects.create(
            user=self.other, country='Bulgaria', town='Sofia',
            address='Private other street 987', phone_num='0888987654',
        )
        response = self.client.get(reverse('account_details'), {'pk': self.other.pk}, secure=True)
        self.assertEqual(response.context['object'].pk, self.user.pk)
        self.assertContains(response, self.user.email)
        self.assertContains(response, self.user.get_name)
        self.assertContains(response, address.address)
        self.assertContains(response, reverse('address edit', kwargs={'pk': address.pk}))
        self.assertContains(response, reverse('address delete', kwargs={'pk': address.pk}))
        self.assertNotContains(response, self.other.email)
        self.assertNotContains(response, 'Private other street 987')
        self.assertNotContains(response, reverse('superuser_panel'))

    def test_edit_page_displays_username_but_has_no_username_form_field(self):
        response = self.client.get(reverse('account_edit'), secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.user.username)
        self.assertIsInstance(response.context['form'], AccountEditForm)
        self.assertEqual(
            list(response.context['form'].fields),
            ['email', 'first_name', 'last_name', 'current_password'],
        )
        self.assertNotContains(response, 'name="username"')
        self.assertFalse(response.context['form'].fields['current_password'].required)
        self.assertFalse(response.context['form'].fields['current_password'].strip)
        self.assertFalse(response.context['form'].fields['first_name'].required)
        self.assertFalse(response.context['form'].fields['last_name'].required)

    def test_names_can_change_without_password_and_session_stays_active(self):
        password_hash = self.user.password
        with self.assertLogs('electryart.audit', level='INFO') as logs, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('account_edit'),
                {**self.payload, 'first_name': 'Plamen', 'last_name': 'Angelov'},
                secure=True,
            )
        self.assertRedirects(response, reverse('account_details'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.last_name), ('Plamen', 'Angelov'))
        self.assertEqual(self.user.email, self.payload['email'])
        self.assertEqual(self.user.password, password_hash)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))
        self.assertTrue(any('PROFILE_UPDATED' in entry for entry in logs.output))

    def test_optional_names_can_be_cleared(self):
        response = self.client.post(
            reverse('account_edit'),
            {**self.payload, 'first_name': '', 'last_name': ''},
            secure=True,
        )
        self.assertRedirects(response, reverse('account_details'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertFalse(self.user.first_name)
        self.assertFalse(self.user.last_name)
        with override('en'):
            response = self.client.get(reverse('account_details'), secure=True)
            self.assertContains(response, '<dd class="information-acc"></dd>', html=True)

    def test_short_name_rejected_using_existing_model_validation(self):
        self.assert_rejected({**self.payload, 'first_name': 'AB'}, 'first_name', 'min_length')

    def test_email_change_requires_current_password(self):
        self.assert_rejected(
            {**self.payload, 'email': 'new@example.com', 'first_name': 'Changed'},
            'current_password', 'password_required',
        )

    def test_wrong_password_does_not_change_any_profile_data(self):
        response = self.assert_rejected(
            {**self.payload, 'email': 'new@example.com', 'first_name': 'Changed',
             'current_password': 'Wrong-password-998!'},
            'current_password', 'incorrect_password',
        )
        self.assertNotContains(response, 'Wrong-password-998!')

    def test_email_change_with_correct_password_keeps_password_hash_and_session(self):
        password_hash = self.user.password
        response = self.client.post(
            reverse('account_edit'),
            {**self.payload, 'email': 'new@example.com', 'current_password': PASSWORD},
            secure=True,
        )
        self.assertRedirects(response, reverse('account_details'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'new@example.com')
        self.assertEqual(self.user.password, password_hash)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))
        self.assertContains(self.client.get(reverse('account_details'), secure=True), 'new@example.com')

    def test_case_only_email_change_also_requires_password_but_can_be_saved(self):
        email = self.user.email.upper()
        self.assert_rejected({**self.payload, 'email': email}, 'current_password', 'password_required')
        response = self.client.post(
            reverse('account_edit'),
            {**self.payload, 'email': email, 'current_password': PASSWORD},
            secure=True,
        )
        self.assertRedirects(response, reverse('account_details'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, User.objects.normalize_email(email))

    def test_duplicate_email_is_rejected_case_insensitively_in_both_languages(self):
        for language, message in (
            ('en', 'An account with this email already exists.'),
            ('bg', 'Вече съществува акаунт с този имейл.'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                for email in (self.other.email, self.other.email.lower(), self.other.email.upper()):
                    with self.subTest(email=email):
                        response = self.assert_rejected(
                            {**self.payload, 'email': email, 'current_password': PASSWORD},
                            'email', 'duplicate_email',
                        )
                        self.assertContains(response, message)

    def test_invalid_or_empty_email_is_rejected(self):
        for email, code in (('', 'required'), ('not-an-email', 'invalid')):
            with self.subTest(email=email):
                self.assert_rejected(
                    {**self.payload, 'email': email, 'current_password': PASSWORD},
                    'email', code,
                )

    def test_current_password_preserves_significant_whitespace(self):
        password = f'  {PASSWORD}  '
        self.user.set_password(password)
        self.user.save(update_fields=['password'])
        self.client.force_login(self.user)
        self.assert_rejected(
            {**self.payload, 'email': 'new@example.com', 'current_password': PASSWORD},
            'current_password', 'incorrect_password',
        )
        response = self.client.post(
            reverse('account_edit'),
            {**self.payload, 'email': 'new@example.com', 'current_password': password},
            secure=True,
        )
        self.assertRedirects(response, reverse('account_details'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'new@example.com')
        self.assertTrue(self.user.check_password(password))

    def test_tampered_post_cannot_change_username_password_privileges_or_other_account(self):
        password_hash = self.user.password
        other_before = User.objects.values().get(pk=self.other.pk)
        response = self.client.post(
            reverse('account_edit'),
            {
                **self.payload, 'first_name': 'Plamen',
                'pk': self.other.pk, 'id': self.other.pk,
                'username': 'tampered_username', 'password': 'replacement',
                'is_superuser': 'on', 'is_staff': 'on', 'is_active': '',
                'deleted_at': '2026-01-01', 'groups': '1', 'user_permissions': '1',
            },
            secure=True,
        )
        self.assertRedirects(response, reverse('account_details'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, 'profile_customer')
        self.assertEqual(self.user.password, password_hash)
        self.assertEqual(self.user.first_name, 'Plamen')
        self.assertTrue(self.user.is_active)
        self.assertFalse(self.user.is_staff)
        self.assertFalse(self.user.is_superuser)
        self.assertIsNone(self.user.deleted_at)
        self.assertFalse(self.user.groups.exists())
        self.assertFalse(self.user.user_permissions.exists())
        self.assertEqual(User.objects.values().get(pk=self.other.pk), other_before)

    def test_csrf_required_for_edit_post(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(
            reverse('account_edit'), {**self.payload, 'first_name': 'Changed'}, secure=True,
        )
        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, 'Peter')

    def test_success_message_and_breadcrumbs_in_both_languages(self):
        for language, home, details, edit, message in (
            ('en', 'Home', 'Profile Details', 'Edit Profile',
             'Your profile has been updated successfully.'),
            ('bg', 'Начало', 'Детайли на профила', 'Редактиране на профила',
             'Вашият профил беше редактиран успешно.'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                edit_response = self.client.get(reverse('account_edit'), secure=True)
                self.assertEqual(
                    [str(crumb['title']) for crumb in edit_response.context['breadcrumbs']],
                    [home, details, edit],
                )
                self.assertEqual(
                    str(edit_response.context['breadcrumbs'][1]['url']), reverse('account_details'),
                )
                response = self.client.post(reverse('account_edit'), self.payload, follow=True, secure=True)
                self.assertRedirects(response, reverse('account_details'))
                self.assertContains(response, message)
                self.assertEqual(
                    [str(crumb['title']) for crumb in response.context['breadcrumbs']],
                    [home, details],
                )
                self.assertNotContains(self.client.get(reverse('account_details'), secure=True), message)

    def test_password_errors_are_localized(self):
        for language, required, incorrect in (
            ('en', 'Enter your current password to change your email address.', 'Incorrect password.'),
            ('bg', 'Въведете текущата си парола, за да промените имейла си.', 'Неправилна парола.'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.assert_rejected(
                    {**self.payload, 'email': 'new@example.com'},
                    'current_password', 'password_required',
                )
                self.assertContains(response, required)
                response = self.assert_rejected(
                    {**self.payload, 'email': 'new@example.com', 'current_password': 'wrong'},
                    'current_password', 'incorrect_password',
                )
                self.assertContains(response, incorrect)

    def test_details_and_edit_templates_are_localized(self):
        Address.objects.create(
            user=self.user, country='Bulgaria', town='Gabrovo',
            courier_company='Courier', courier_office='Center',
            phone_num='0888123456', is_default=True,
        )
        for language, details_text, edit_text in (
            ('en',
             ('Profile Details', 'Name', 'Username', 'Email', 'Delivery Addresses', 'Add Address',
              'Default', 'Edit Address', 'Delete', 'Courier office:', 'Edit Profile',
              'Change Password', 'My Orders', 'Deactivate account', 'Permanently delete account'),
             ('Edit Profile', 'Your username cannot be changed.', 'First name (optional)',
              'Last name (optional)', 'Enter email', 'Enter first name', 'Enter last name',
              'Current password', 'Enter current password', 'Required only when changing your email address.',
              'Save Changes', 'Cancel')),
            ('bg',
             ('Детайли на профила', 'Име', 'Потребителско име', 'Имейл', 'Адреси за доставка',
              'Добави адрес', 'По подразбиране', 'Редактирай адреса', 'Изтрий', 'Courier офис:',
              'Редактиране на профила', 'Смяна на паролата', 'Моите поръчки',
              'Деактивиране на акаунта', 'Окончателно изтриване на акаунта'),
             ('Редактиране на профила', 'Потребителското име не може да бъде променяно.',
              'Име (незадължително)', 'Фамилия (незадължително)', 'Въведете имейл', 'Въведете име',
              'Въведете фамилия', 'Текуща парола', 'Въведете текущата парола',
              'Изисква се само при промяна на имейла.', 'Запази промените', 'Отказ')),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                details = self.client.get(reverse('account_details'), secure=True)
                edit = self.client.get(reverse('account_edit'), secure=True)
                for phrase in details_text:
                    self.assertContains(details, phrase)
                for phrase in edit_text:
                    self.assertContains(edit, phrase)

    def test_empty_addresses_message_is_localized(self):
        for language, message in (
            ('en', 'You have no delivery addresses yet.'),
            ('bg', 'Все още нямате адреси за доставка.'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                self.assertContains(self.client.get(reverse('account_details'), secure=True), message)

    def test_superuser_panel_link_is_shown_only_to_superuser(self):
        self.user.is_staff = True
        self.user.is_superuser = True
        self.user.save(update_fields=['is_staff', 'is_superuser'])
        response = self.client.get(reverse('account_details'), secure=True)
        self.assertContains(response, reverse('superuser_panel'))
        self.assertNotContains(response, reverse('account_delete'))
