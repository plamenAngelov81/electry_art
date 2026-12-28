"""Issue #40 H.3: password change, reset, delivery and localization."""

from datetime import datetime, timedelta
from smtplib import SMTPException
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model, SESSION_KEY
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.utils.translation import override

from electry_art.user_profiles.forms import (
    AccountPasswordChangeForm, AccountPasswordResetForm, AccountSetPasswordForm,
)


User = get_user_model()
OLD_PASSWORD = 'A!43-Oak-and-Moon-92'
NEW_PASSWORD = 'B!82-River-and-Stone-46'


class PasswordManagementBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username='password_customer',
            email='Password.Customer@example.com',
            password=OLD_PASSWORD,
            first_name='Peter',
            last_name='Smith',
        )
        cls.other = User.objects.create_user(
            username='other_customer',
            email='other@example.com',
            password=OLD_PASSWORD,
        )

    def setUp(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        self.new_passwords = {
            'new_password1': NEW_PASSWORD,
            'new_password2': NEW_PASSWORD,
        }

    def reset_path(self, user=None, token=None):
        user = user or self.user
        token = token if token is not None else default_token_generator.make_token(user)
        return reverse('password_reset_confirm', kwargs={
            'uidb64': urlsafe_base64_encode(force_bytes(user.pk)),
            'token': token,
        })

    def open_valid_reset(self, client=None, path=None):
        client = client or self.client
        response = client.get(path or self.reset_path(), secure=True)
        self.assertEqual(response.status_code, 302)
        form_path = urlsplit(response['Location']).path
        self.assertTrue(form_path.endswith('/set-password/'))
        form_response = client.get(form_path, secure=True)
        self.assertEqual(form_response.status_code, 200)
        self.assertTrue(form_response.context['validlink'])
        return form_path

    def assert_invalid_reset(self, response, language='en'):
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['validlink'])
        self.assertIsNone(response.context['form'])
        self.assertNotContains(response, 'name="new_password1"')
        self.assertNotContains(response, 'name="new_password2"')
        self.assertNotContains(response, 'class="password-form"')
        self.assertContains(response, reverse('reset_password'))
        self.assertContains(response, 'Invalid or expired link' if language == 'en' else 'Невалиден или изтекъл линк')


class ChangePasswordTests(PasswordManagementBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.payload = {'old_password': OLD_PASSWORD, **self.new_passwords}

    def assert_change_rejected(self, payload, field, code):
        old_hash = User.objects.get(pk=self.user.pk).password
        response = self.client.post(reverse('change_password'), payload, secure=True)
        self.assertEqual(response.status_code, 200)
        errors = response.context['form'].errors.as_data()
        self.assertIn(field, errors)
        self.assertIn(code, [error.code for error in errors[field]])
        self.user.refresh_from_db()
        self.assertEqual(self.user.password, old_hash)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))
        return response

    def test_guest_requires_login_for_change_get_post_and_done(self):
        self.client.logout()
        for route, method in (
            ('change_password', 'get'),
            ('change_password', 'post'),
            ('password_change_done', 'get'),
        ):
            with self.subTest(route=route, method=method):
                path = reverse(route)
                response = getattr(self.client, method)(
                    path, self.payload if method == 'post' else {}, secure=True,
                )
                self.assertEqual(response.status_code, 302)
                location = urlsplit(response['Location'])
                self.assertEqual(location.path, reverse('account_login'))
                self.assertEqual(parse_qs(location.query).get('next'), [path])

    def test_change_password_keeps_current_session_and_invalidates_other_session(self):
        other_session = Client()
        other_session.force_login(self.user)
        other_before = self.other.password
        old_hash = self.user.password
        with self.assertLogs('electryart.audit', level='INFO') as logs, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('change_password'), self.payload, secure=True)
        self.assertRedirects(response, reverse('password_change_done'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertFalse(self.user.check_password(OLD_PASSWORD))
        self.assertNotEqual(self.user.password, old_hash)
        self.assertNotEqual(self.user.password, NEW_PASSWORD)
        self.assertEqual(User.objects.get(pk=self.other.pk).password, other_before)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))
        self.assertContains(self.client.get(reverse('account_details'), secure=True), self.user.username)
        self.assertEqual(other_session.get(reverse('account_details'), secure=True).status_code, 302)
        self.assertNotIn(SESSION_KEY, other_session.session)
        self.assertTrue(any('PASSWORD_CHANGED' in entry for entry in logs.output))
        self.assertNotIn(NEW_PASSWORD, '\n'.join(logs.output))

    def test_change_requires_current_password(self):
        self.assert_change_rejected({**self.payload, 'old_password': ''}, 'old_password', 'required')

    def test_change_rejects_wrong_password_and_clears_password_inputs(self):
        response = self.assert_change_rejected(
            {**self.payload, 'old_password': 'Incorrect-password-445'},
            'old_password', 'password_incorrect',
        )
        self.assertNotContains(response, 'Incorrect-password-445')
        self.assertNotContains(response, NEW_PASSWORD)

    def test_change_rejects_mismatched_new_passwords(self):
        self.assert_change_rejected(
            {**self.payload, 'new_password2': 'Different-password-1!'},
            'new_password2', 'password_mismatch',
        )

    def test_change_enforces_existing_password_validators(self):
        self.assert_change_rejected(
            {**self.payload, 'new_password1': '12345678', 'new_password2': '12345678'},
            'new_password2', 'password_entirely_numeric',
        )

    def test_change_password_preserves_significant_whitespace(self):
        old = f'  {OLD_PASSWORD}  '
        new = f'  {NEW_PASSWORD}  '
        self.user.set_password(old)
        self.user.save(update_fields=['password'])
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('change_password'),
            {'old_password': old, 'new_password1': new, 'new_password2': new},
            secure=True,
        )
        self.assertRedirects(response, reverse('password_change_done'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(new))
        self.assertFalse(self.user.check_password(new.strip()))

    def test_change_password_has_csrf_protection(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(reverse('change_password'), self.payload, secure=True)
        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD_PASSWORD))

    def test_change_form_and_done_localized_and_breadcrumbs(self):
        for language, title, labels, placeholders, home, profile, success, back in (
            ('en', 'Change Password',
             ('Current password', 'New password', 'Confirm new password'),
             ('Enter current password', 'Enter new password', 'Confirm new password'),
             'Home', 'Profile Details', 'Password change successful', 'Back to Profile'),
            ('bg', 'Смяна на паролата',
             ('Текуща парола', 'Нова парола', 'Потвърдете новата парола'),
             ('Въведете текущата парола', 'Въведете новата парола', 'Потвърдете новата парола'),
             'Начало', 'Детайли на профила', 'Успешна промяна на паролата', 'Обратно към профила'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse('change_password'), secure=True)
                self.assertContains(response, f'<h1>{title}</h1>', html=True)
                self.assertEqual(
                    [str(crumb['title']) for crumb in response.context['breadcrumbs']],
                    [home, profile, title],
                )
                self.assertEqual(str(response.context['breadcrumbs'][1]['url']), reverse('account_details'))
                form = response.context['form']
                self.assertIsInstance(form, AccountPasswordChangeForm)
                for field, label, placeholder in zip(
                    ('old_password', 'new_password1', 'new_password2'), labels, placeholders,
                ):
                    self.assertEqual(str(form.fields[field].label), label)
                    self.assertEqual(str(form.fields[field].widget.attrs['placeholder']), placeholder)
                    self.assertFalse(form.fields[field].strip)
                self.assertTrue(form.fields['new_password1'].help_text)
                done = self.client.get(reverse('password_change_done'), secure=True)
                self.assertContains(done, success)
                self.assertContains(done, back)

    def test_change_errors_are_localized(self):
        for language, wrong, mismatch in (
            ('en', 'Incorrect password.', 'The two passwords do not match.'),
            ('bg', 'Неправилна парола.', 'Двете пароли не съвпадат.'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.assert_change_rejected(
                    {**self.payload, 'old_password': 'wrong'}, 'old_password', 'password_incorrect',
                )
                self.assertContains(response, wrong)
                response = self.assert_change_rejected(
                    {**self.payload, 'new_password2': 'different'}, 'new_password2', 'password_mismatch',
                )
                self.assertContains(response, mismatch)


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    DEFAULT_FROM_EMAIL='shop@example.com',
    SITE_BASE_URL='https://shop.example.test',
)
class PasswordResetRequestTests(PasswordManagementBase):
    def request_reset(self, email=None, **extra):
        return self.client.post(
            reverse('reset_password'),
            {'email': self.user.email if email is None else email},
            secure=True,
            **extra,
        )

    def test_reset_request_uses_plain_text_configured_origin_and_real_backend_result(self):
        with override_settings(ALLOWED_HOSTS=['testserver', 'other-host.example.test']):
            with self.assertLogs('electryart.audit', level='INFO') as logs:
                response = self.request_reset(HTTP_HOST='other-host.example.test')
        self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [self.user.email])
        self.assertEqual(message.from_email, 'shop@example.com')
        self.assertEqual(message.subject, 'ElectryArt - Password reset')
        self.assertEqual(message.content_subtype, 'plain')
        self.assertFalse(getattr(message, 'alternatives', []))
        link = next(line for line in message.body.splitlines() if line.startswith('https://'))
        self.assertTrue(link.startswith('https://shop.example.test/en/profile/reset/'))
        self.assertNotIn('other-host.example.test', message.body)
        self.assertNotIn(OLD_PASSWORD, message.body)
        output = '\n'.join(logs.output)
        self.assertIn('PASSWORD_RESET_REQUESTED', output)
        self.assertIn('PASSWORD_RESET_EMAIL_SENT', output)
        self.assertNotIn('PASSWORD_RESET_EMAIL_FAILED', output)
        self.assertNotIn(self.user.email, output)
        self.assertNotIn(link, output)
        self.open_valid_reset(path=urlsplit(link).path)

    def test_reset_email_matches_case_insensitively_and_uses_stored_recipient(self):
        response = self.request_reset(self.user.email.upper())
        self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])

    def test_reset_email_locale_subject_body_and_link(self):
        for language, subject, validity in (
            ('en', 'ElectryArt - Password reset', 'This link is valid for one hour.'),
            ('bg', 'ElectryArt - Възстановяване на паролата', 'Линкът е валиден в продължение на един час.'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                mail.outbox.clear()
                response = self.request_reset()
                self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
                self.assertEqual(len(mail.outbox), 1)
                message = mail.outbox[0]
                self.assertEqual(message.subject, subject)
                self.assertIn(validity, message.body)
                self.assertIn(f'https://shop.example.test/{language}/profile/reset/', message.body)

    @override_settings(SITE_BASE_URL='http://127.0.0.1:8000')
    def test_reset_email_uses_configured_debug_origin(self):
        response = self.request_reset()
        self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('http://127.0.0.1:8000/en/profile/reset/', mail.outbox[0].body)

    def test_unknown_email_public_response_is_same_without_false_sent_log(self):
        with self.assertLogs('electryart.audit', level='INFO') as logs:
            response = self.request_reset('unknown@example.com')
        self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)
        output = '\n'.join(logs.output)
        self.assertIn('PASSWORD_RESET_REQUESTED', output)
        self.assertIn('PASSWORD_RESET_EMAIL_SKIPPED', output)
        self.assertNotIn('PASSWORD_RESET_EMAIL_SENT', output)
        response = self.client.get(reverse('password_reset_done'), secure=True)
        self.assertContains(response, 'Password reset request received')
        self.assertContains(response, 'If an eligible account exists for the email address')
        self.assertNotContains(response, 'unknown@example.com')

    def test_inactive_account_does_not_receive_reset_email(self):
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        with self.assertLogs('electryart.audit', level='INFO') as logs:
            response = self.request_reset()
        self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn('PASSWORD_RESET_EMAIL_SKIPPED', '\n'.join(logs.output))
        self.assertNotIn('PASSWORD_RESET_EMAIL_SENT', '\n'.join(logs.output))

    def test_unusable_password_does_not_receive_reset_email(self):
        self.user.set_unusable_password()
        self.user.save(update_fields=['password'])
        response = self.request_reset()
        self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)

    def test_deleted_account_does_not_receive_reset_email(self):
        from django.utils import timezone
        self.user.deleted_at = timezone.now()
        self.user.is_active = False
        self.user.save(update_fields=['deleted_at', 'is_active'])
        response = self.request_reset()
        self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)

    def test_smtp_exception_keeps_generic_response_and_logs_failure_without_secrets(self):
        with patch(
            'electry_art.user_profiles.forms.EmailMessage.send',
            side_effect=SMTPException('private SMTP details'),
        ):
            with self.assertLogs('electryart.audit', level='INFO') as logs:
                response = self.request_reset()
        self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)
        output = '\n'.join(logs.output)
        self.assertIn('PASSWORD_RESET_EMAIL_FAILED', output)
        self.assertNotIn('PASSWORD_RESET_EMAIL_SENT', output)
        self.assertNotIn('private SMTP details', output)
        self.assertNotIn(self.user.email, output)
        self.assertContains(
            self.client.get(reverse('password_reset_done'), secure=True),
            'Password reset request received',
        )

    def test_backend_zero_result_is_logged_as_failure_not_sent(self):
        with patch('electry_art.user_profiles.forms.EmailMessage.send', return_value=0):
            with self.assertLogs('electryart.audit', level='INFO') as logs:
                response = self.request_reset()
        self.assertRedirects(response, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)
        output = '\n'.join(logs.output)
        self.assertIn('PASSWORD_RESET_EMAIL_FAILED', output)
        self.assertNotIn('PASSWORD_RESET_EMAIL_SENT', output)

    def test_reset_request_rejects_invalid_email(self):
        response = self.request_reset('invalid-email')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['form'].errors.as_data()['email'][0].code, 'invalid')
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_request_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post(reverse('reset_password'), {'email': self.user.email}, secure=True)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_request_and_done_localized(self):
        for language, heading, placeholder, button, done_heading, breadcrumb_home in (
            ('en', 'Password Reset', 'Enter email', 'Send Reset Link',
             'Password reset request received', 'Home'),
            ('bg', 'Възстановяване на паролата', 'Въведете имейл', 'Изпрати линк за възстановяване',
             'Заявката за възстановяване е получена', 'Начало'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse('reset_password'), secure=True)
                self.assertContains(response, f'<h1>{heading}</h1>', html=True)
                self.assertContains(response, button)
                form = response.context['form']
                self.assertIsInstance(form, AccountPasswordResetForm)
                self.assertEqual(str(form.fields['email'].widget.attrs['placeholder']), placeholder)
                self.assertEqual(
                    [str(crumb['title']) for crumb in response.context['breadcrumbs']],
                    [breadcrumb_home, heading],
                )
                done = self.client.get(reverse('password_reset_done'), secure=True)
                self.assertContains(done, done_heading)
                self.assertContains(done, reverse('account_login'))


class PasswordResetConfirmTests(PasswordManagementBase):
    def test_timeout_is_one_hour(self):
        self.assertEqual(settings.PASSWORD_RESET_TIMEOUT, 3600)

    def test_valid_token_redirects_to_form_without_raw_token(self):
        path = self.reset_path()
        form_path = self.open_valid_reset(path=path)
        self.assertNotEqual(form_path, path)
        self.assertNotIn(path.rstrip('/').split('/')[-1], form_path)
        response = self.client.get(form_path, secure=True)
        self.assertIsInstance(response.context['form'], AccountSetPasswordForm)
        self.assertContains(response, 'name="new_password1"')
        self.assertContains(response, 'name="new_password2"')
        self.assertNotContains(response, 'name="old_password"')
        self.assertIn('no-store', response['Cache-Control'])

    def test_invalid_token_does_not_show_password_form(self):
        self.assert_invalid_reset(self.client.get(self.reset_path(token='invalid-token'), secure=True))

    def test_invalid_uid_does_not_show_password_form(self):
        path = reverse('password_reset_confirm', kwargs={'uidb64': 'invalid-uid', 'token': 'invalid-token'})
        self.assert_invalid_reset(self.client.get(path, secure=True))

    def test_expired_token_does_not_show_password_form(self):
        past = datetime.now() - timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT + 10)
        with patch.object(default_token_generator, '_now', return_value=past):
            path = self.reset_path()
        self.assert_invalid_reset(self.client.get(path, secure=True))

    def test_direct_set_password_url_without_session_token_is_invalid(self):
        self.assert_invalid_reset(self.client.get(self.reset_path(token='set-password'), secure=True))

    def test_deactivation_after_link_issued_blocks_reset(self):
        path = self.reset_path()
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        self.assert_invalid_reset(self.client.get(path, secure=True))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD_PASSWORD))

    def test_deactivation_after_form_opened_blocks_post(self):
        form_path = self.open_valid_reset()
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        self.assert_invalid_reset(self.client.post(form_path, self.new_passwords, secure=True))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD_PASSWORD))

    def test_changed_email_invalidates_previously_issued_token(self):
        path = self.reset_path()
        self.user.email = 'changed@example.com'
        self.user.save(update_fields=['email'])
        self.assert_invalid_reset(self.client.get(path, secure=True))

    def test_reset_rejects_mismatched_and_weak_passwords_without_consuming_link(self):
        form_path = self.open_valid_reset()
        old_hash = self.user.password
        for data, code in (
            ({'new_password1': NEW_PASSWORD, 'new_password2': 'different'}, 'password_mismatch'),
            ({'new_password1': '12345678', 'new_password2': '12345678'}, 'password_entirely_numeric'),
        ):
            with self.subTest(code=code):
                response = self.client.post(form_path, data, secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['validlink'])
                errors = response.context['form'].errors.as_data()['new_password2']
                self.assertIn(code, [error.code for error in errors])
                self.user.refresh_from_db()
                self.assertEqual(self.user.password, old_hash)
        self.assertTrue(self.client.get(form_path, secure=True).context['validlink'])

    def test_reset_changes_password_requires_new_login_and_invalidates_old_sessions(self):
        previous_session = Client()
        previous_session.force_login(self.user)
        self.user.refresh_from_db()  # last_login participates in the reset token.
        old_hash = self.user.password
        form_path = self.open_valid_reset()
        with self.assertLogs('electryart.audit', level='INFO') as logs, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(form_path, self.new_passwords, secure=True)
        self.assertRedirects(response, reverse('password_reset_complete'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertFalse(self.user.check_password(OLD_PASSWORD))
        self.assertNotEqual(self.user.password, old_hash)
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertIn('PASSWORD_RESET_COMPLETED', '\n'.join(logs.output))
        self.assertNotIn(NEW_PASSWORD, '\n'.join(logs.output))
        self.assertEqual(previous_session.get(reverse('account_details'), secure=True).status_code, 302)
        self.assertNotIn(SESSION_KEY, previous_session.session)
        response = self.client.post(
            reverse('account_login'), {'username': self.user.username, 'password': NEW_PASSWORD},
            secure=True,
        )
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

    def test_successful_token_cannot_be_used_again(self):
        original_path = self.reset_path()
        form_path = self.open_valid_reset(path=original_path)
        response = self.client.post(form_path, self.new_passwords, secure=True)
        self.assertRedirects(response, reverse('password_reset_complete'), fetch_redirect_response=False)
        self.assert_invalid_reset(self.client.get(original_path, secure=True))
        self.assert_invalid_reset(self.client.get(form_path, secure=True))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))

    def test_reset_from_authenticated_browser_requires_fresh_login(self):
        self.client.force_login(self.other)
        other_hash = self.other.password
        form_path = self.open_valid_reset()
        response = self.client.post(form_path, self.new_passwords, secure=True)
        self.assertRedirects(response, reverse('password_reset_complete'), fetch_redirect_response=False)
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertEqual(User.objects.get(pk=self.other.pk).password, other_hash)

    def test_reset_confirm_post_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        form_path = self.open_valid_reset(client=client)
        response = client.post(form_path, self.new_passwords, secure=True)
        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD_PASSWORD))

    def test_reset_confirm_invalid_and_complete_pages_localized(self):
        for language, title, set_button, invalid_title, complete in (
            ('en', 'Enter new password', 'Set New Password', 'Invalid or expired link', 'Your password was reset'),
            ('bg', 'Въведете новата парола', 'Задай нова парола', 'Невалиден или изтекъл линк',
             'Паролата ви беше възстановена'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                form_path = self.open_valid_reset()
                response = self.client.get(form_path, secure=True)
                self.assertContains(response, f'<h1>{title}</h1>', html=True)
                self.assertContains(response, set_button)
                self.assertEqual(str(response.context['breadcrumbs'][-1]['title']), title)
                invalid = self.client.get(self.reset_path(token='bad-token'), secure=True)
                self.assert_invalid_reset(invalid, language=language)
                self.assertEqual(str(invalid.context['breadcrumbs'][-1]['title']), invalid_title)
                done = self.client.get(reverse('password_reset_complete'), secure=True)
                self.assertContains(done, complete)
                self.assertContains(done, reverse('account_login'))
