"""Issue #40 H.1 regression tests for registration, sign-in and sign-out."""

from html import unescape

from django.conf import settings
from django.contrib.auth import get_user_model, SESSION_KEY
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.html import conditional_escape
from django.utils.translation import override

from electry_art.cart.models import Cart, CartItem
from electry_art.cart.utils import SessionCart
from electry_art.products.models import Product, ProductColor, ProductMaterial, ProductType
from electry_art.user_profiles.forms import CreateProfileForm


User = get_user_model()
PASSWORD = 'A!43-Oak-and-Moon-92'


class RegistrationTests(TestCase):
    def setUp(self):
        self.payload = {
            'username': 'register_customer',
            'email': 'new.customer@example.com',
            'first_name': '',
            'last_name': '',
            'password1': PASSWORD,
            'password2': PASSWORD,
        }

    def assert_rejected(self, data, field):
        response = self.client.post(reverse('account_register'), data, secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(field, response.context['form'].errors)
        self.assertFalse(User.objects.filter(username=data['username']).exists())
        self.assertNotIn(SESSION_KEY, self.client.session)
        return response

    def test_registration_automatically_logs_in_without_optional_names(self):
        response = self.client.post(reverse('account_register'), self.payload, secure=True)
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        user = User.objects.get(username=self.payload['username'])
        self.assertFalse(user.first_name)
        self.assertFalse(user.last_name)
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.check_password(PASSWORD))
        self.assertNotEqual(user.password, PASSWORD)
        self.assertEqual(self.client.session[SESSION_KEY], str(user.pk))

    def test_registration_preserves_password_whitespace(self):
        password = f'  {PASSWORD}  '
        data = {**self.payload, 'password1': password, 'password2': password}
        response = self.client.post(reverse('account_register'), data, secure=True)
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        user = User.objects.get(username=data['username'])
        self.assertTrue(user.check_password(password))
        self.assertFalse(user.check_password(password.strip()))

        self.client.post(reverse('account_logout'), secure=True)
        response = self.client.post(
            reverse('account_login'),
            {'username': user.username, 'password': password},
            secure=True,
        )
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        self.assertEqual(self.client.session[SESSION_KEY], str(user.pk))

    def test_registration_keeps_django_password_help_and_no_stripping(self):
        form = CreateProfileForm()
        for field in ('password1', 'password2'):
            self.assertFalse(form.fields[field].strip)
            self.assertTrue(form.fields[field].help_text)
            self.assertEqual(form.fields[field].widget.attrs['autocomplete'], 'new-password')

    def test_registration_rejects_mismatched_passwords(self):
        self.assert_rejected({**self.payload, 'password2': 'Different-Password!42'}, 'password2')

    def test_registration_rejects_weak_password(self):
        self.assert_rejected({**self.payload, 'password1': '12345678', 'password2': '12345678'}, 'password2')

    def test_registration_rejects_invalid_email(self):
        self.assert_rejected({**self.payload, 'email': 'not-an-email'}, 'email')

    def test_registration_requires_email(self):
        self.assert_rejected({**self.payload, 'email': ''}, 'email')

    def test_registration_rejects_short_username(self):
        self.assert_rejected({**self.payload, 'username': 'abc'}, 'username')

    def test_registration_rejects_case_insensitive_duplicate_email(self):
        User.objects.create_user(username='another_customer', email='New.Customer@example.com', password=PASSWORD)
        for language, message in (
            ('en', 'An account with this email already exists.'),
            ('bg', 'Вече съществува акаунт с този имейл.'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                for email in ('New.Customer@example.com', 'new.customer@example.com', 'NEW.CUSTOMER@EXAMPLE.COM'):
                    with self.subTest(email=email):
                        response = self.assert_rejected({**self.payload, 'email': email}, 'email')
                        self.assertEqual(response.context['form'].errors.as_data()['email'][0].code, 'duplicate_email')
                        self.assertContains(response, message)
        self.assertEqual(User.objects.count(), 1)

    def test_registration_rejects_duplicate_username(self):
        existing = User.objects.create_user(
            username=self.payload['username'], email='different@example.com', password=PASSWORD,
        )
        for language, message in (
            ('en', 'An account with this username already exists.'),
            ('bg', 'Вече съществува акаунт с това потребителско име.'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                for username in (existing.username, existing.username.upper()):
                    response = self.client.post(
                        reverse('account_register'), {**self.payload, 'username': username}, secure=True,
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertIn('username', response.context['form'].errors)
                    self.assertContains(response, message)
        self.assertEqual(User.objects.filter(username__iexact=existing.username).count(), 1)
        self.assertFalse(User.objects.filter(email=self.payload['email']).exists())

    def test_registration_localization(self):
        for language, heading, button, labels, placeholders in (
            ('en', 'Create Profile', 'Register',
             ['Username', 'Email', 'First name (optional)', 'Last name (optional)', 'Password', 'Confirm password'],
             ['Enter username', 'Enter email', 'Enter first name', 'Enter last name', 'Enter password', 'Confirm password']),
            ('bg', 'Създаване на профил', 'Регистрация',
             ['Потребителско име', 'Имейл', 'Име (незадължително)', 'Фамилия (незадължително)', 'Парола', 'Потвърдете паролата'],
             ['Въведете потребителско име', 'Въведете имейл', 'Въведете име', 'Въведете фамилия', 'Въведете парола', 'Потвърдете паролата']),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse('account_register'), secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'<h1>{heading}</h1>', html=True)
                self.assertContains(response, f'<button type="submit" class="btn-register">{button}</button>', html=True)
                form = response.context['form']
                for field, label, placeholder in zip(
                    ('username', 'email', 'first_name', 'last_name', 'password1', 'password2'),
                    labels, placeholders,
                ):
                    self.assertEqual(str(form.fields[field].label), label)
                    self.assertEqual(str(form.fields[field].widget.attrs['placeholder']), placeholder)
                self.assertContains(response, f'href="{reverse("account_login")}"')
                self.assertContains(response, 'Already have an account?' if language == 'en' else 'Вече имате акаунт?')
                self.assertFalse(form.fields['first_name'].required)
                self.assertFalse(form.fields['last_name'].required)


class LoginLogoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username='active_customer', email='active@example.com', password=PASSWORD,
        )
        cls.other = User.objects.create_user(
            username='other_customer', email='other@example.com', password=PASSWORD,
        )
        cls.inactive = User.objects.create_user(
            username='inactive_customer', email='inactive@example.com',
            password=PASSWORD, is_active=False,
        )

    def assert_login_rejected(self, username, password):
        response = self.client.post(
            reverse('account_login'),
            {'username': username, 'password': password},
            secure=True,
        )
        self.assertEqual(response.status_code, 200)
        errors = response.context['form'].non_field_errors()
        self.assertEqual(len(errors), 1)
        self.assertContains(response, str(conditional_escape(errors[0])), count=1)
        self.assertNotIn(SESSION_KEY, self.client.session)
        return response

    def test_login_succeeds_with_username_and_password(self):
        response = self.client.post(
            reverse('account_login'), {'username': self.user.username, 'password': PASSWORD}, secure=True,
        )
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

    def test_login_rejects_email_as_identifier(self):
        self.assert_login_rejected(self.user.email, PASSWORD)

    def test_login_rejects_wrong_password_and_shows_error_once(self):
        for language in ('en', 'bg'):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.assert_login_rejected(self.user.username, 'incorrect')
                message = 'Invalid username or password.' if language == 'en' else 'Невалидно потребителско име или парола.'
                self.assertContains(response, message, count=1)

    def test_login_rejects_inactive_user(self):
        self.assert_login_rejected(self.inactive.username, PASSWORD)

    def test_authenticated_user_get_login_and_register_redirect_home(self):
        self.client.force_login(self.user)
        for language in ('en', 'bg'):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                for name in ('account_login', 'account_register'):
                    with self.subTest(name=name):
                        response = self.client.get(
                            reverse(name), {'next': reverse('account_details')}, secure=True,
                        )
                        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

    def test_authenticated_user_cannot_switch_account_via_login_post(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('account_login'),
            {'username': self.other.username, 'password': PASSWORD, 'next': reverse('account_details')},
            secure=True,
        )
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

    def test_authenticated_user_cannot_register_another_account(self):
        self.client.force_login(self.user)
        count = User.objects.count()
        response = self.client.post(
            reverse('account_register'),
            {'username': 'unwanted_registration', 'email': 'unwanted@example.com',
             'password1': PASSWORD, 'password2': PASSWORD},
            secure=True,
        )
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        self.assertEqual(User.objects.count(), count)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

    def test_login_localization_and_links(self):
        for language, title, labels, placeholders, forgot, register_prompt in (
            ('en', 'Sign In', ['Username', 'Password'], ['Enter username', 'Enter password'],
             'Forgotten password', "Don't have an account?"),
            ('bg', 'Вход', ['Потребителско име', 'Парола'], ['Въведете потребителско име', 'Въведете парола'],
             'Забравена парола', 'Нямате акаунт?'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse('account_login'), secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'<h1>{title}</h1>', html=True)
                self.assertContains(response, f'<button type="submit" class="btn-signin">{title}</button>', html=True)
                self.assertContains(response, forgot)
                self.assertIn(register_prompt, unescape(response.content.decode()))
                self.assertContains(response, f'href="{reverse("reset_password")}"')
                self.assertContains(response, f'href="{reverse("account_register")}"')
                form = response.context['form']
                for field, label, placeholder in zip(('username', 'password'), labels, placeholders):
                    self.assertEqual(str(form.fields[field].label), label)
                    self.assertEqual(str(form.fields[field].widget.attrs['placeholder']), placeholder)

    def test_logout_requires_post_and_clears_session(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('account_logout'), secure=True)
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

        response = self.client.post(reverse('account_logout'), secure=True)
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        self.assertNotIn(SESSION_KEY, self.client.session)

        response = self.client.get(reverse('account_details'), secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse('account_login') + '?next='))

    def test_authentication_post_requests_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        for name in ('account_login', 'account_register'):
            with self.subTest(name=name):
                response = client.post(reverse(name), secure=True, HTTP_ORIGIN='https://testserver')
                self.assertEqual(response.status_code, 403)

        client.force_login(self.user)
        response = client.post(reverse('account_logout'), secure=True, HTTP_ORIGIN='https://testserver')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(client.session[SESSION_KEY], str(self.user.pk))

    def test_logout_accepts_valid_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.get(reverse('account_details'), secure=True)
        self.assertEqual(response.status_code, 200)
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(
            reverse('account_logout'), {'csrfmiddlewaretoken': token},
            secure=True, HTTP_ORIGIN='https://testserver',
        )
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        self.assertNotIn(SESSION_KEY, client.session)


class AuthenticationCartSeparationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.product = Product.objects.create(
            name_en='Authentication test product', name_bg='Тестов продукт',
            description_en='Test description', description_bg='Описание',
            serial_number='AUTH40H1', type=ProductType.objects.create(name='Auth type'),
            material=ProductMaterial.objects.create(name='Auth wood'),
            color=ProductColor.objects.create(name='Auth color'),
            size='10x10', weight='1.000', price='9.99',
            product_image='test_images/auth_product.jpg', is_available=True,
        )
        cls.user = User.objects.create_user(
            username='cart_customer', email='cart@example.com', password=PASSWORD,
        )

    def add_guest_product(self):
        response = self.client.post(reverse('add_to_cart', kwargs={'pk': self.product.pk}), secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.session[SessionCart.SESSION_KEY][str(self.product.pk)], 1)

    def test_login_does_not_merge_guest_cart_into_account_cart(self):
        cart = Cart.objects.create(user=self.user)
        item = CartItem.objects.create(cart=cart, product=self.product, quantity=2)
        self.add_guest_product()
        response = self.client.post(
            reverse('account_login'),
            {'username': self.user.username, 'password': PASSWORD}, secure=True,
        )
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        item.refresh_from_db()
        self.assertEqual(item.quantity, 2)
        self.assertEqual(cart.items.count(), 1)

    def test_registration_does_not_transfer_guest_cart_to_new_account(self):
        self.add_guest_product()
        response = self.client.post(
            reverse('account_register'),
            {'username': 'new_cart_customer', 'email': 'new.cart@example.com',
             'password1': PASSWORD, 'password2': PASSWORD},
            secure=True,
        )
        self.assertRedirects(response, reverse('index'), fetch_redirect_response=False)
        user = User.objects.get(username='new_cart_customer')
        self.assertEqual(self.client.session[SESSION_KEY], str(user.pk))
        self.assertFalse(CartItem.objects.filter(cart__user=user).exists())
