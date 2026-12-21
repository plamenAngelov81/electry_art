from unittest.mock import patch

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.templatetags.static import static
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from electry_art.site_support.models import Inquiry
from electry_art.site_support.views import SupportSiteIndexView


class SupportSiteIndexTests(TestCase):
    def assert_support_center(self, language, heading, introduction, open_label, cards):
        with override(language):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            response = self.client.get(reverse('site-support-index'), secure=True)

            self.assertEqual(response.status_code, 200)
            self.assertTemplateUsed(response, 'site_support/site_support_index.html')
            self.assertContains(response, f'<h1>{heading}</h1>', html=True)
            self.assertContains(response, f'<p>{introduction}</p>', html=True)
            self.assertContains(response, static('css/site_support/support.css'))
            self.assertNotContains(response, 'site_supp_index.css')

            self.assertEqual(len(response.context['support_links']), 6)
            for url_name, title, description in cards:
                with self.subTest(language=language, url_name=url_name):
                    url = reverse(url_name)
                    self.assertContains(
                        response,
                        f'<a href="{url}" class="support-card">'
                        '<div class="support-card-content">'
                        f'<h3>{title}</h3>'
                        f'<p>{description}</p>'
                        f'<span class="support-link">{open_label}</span>'
                        '</div></a>',
                        html=True,
                        count=1,
                    )

    def test_support_center_in_english(self):
        self.assert_support_center(
            'en',
            'Support Center',
            'Here you can find information about our policies, delivery, returns, '
            'and how to contact us for additional questions or support.',
            'Open →',
            [
                ('terms', 'Terms of Use', 'Rules for using ElectryArt.'),
                ('delivery', 'Delivery', 'Shipping methods, costs, and delivery times.'),
                ('returns', 'Returns', 'How to return an order and get a refund.'),
                ('privacy', 'Privacy', 'How we handle and protect your personal data.'),
                ('inquiry', 'Inquiry', 'Contact us if you have questions or need support.'),
                ('cookie_policy', 'Cookies', 'Cookie Policy.'),
            ],
        )

    def test_support_center_in_bulgarian(self):
        self.assert_support_center(
            'bg',
            'Център за поддръжка',
            'Тук можете да намерите информация за нашите политики, доставката, '
            'връщането на продукти и как да се свържете с нас при допълнителни '
            'въпроси или нужда от съдействие.',
            'Отвори →',
            [
                ('terms', 'Условия за ползване', 'Правила за ползване на ElectryArt.'),
                ('delivery', 'Доставка', 'Начини, разходи и срокове за доставка.'),
                ('returns', 'Връщане', 'Как да върнете поръчка и да получите възстановяване на сумата.'),
                ('privacy', 'Поверителност', 'Как обработваме и защитаваме вашите лични данни.'),
                ('inquiry', 'Запитване', 'Свържете се с нас, ако имате въпроси или се нуждаете от съдействие.'),
                ('cookie_policy', 'Бисквитки', 'Политика за бисквитките.'),
            ],
        )

    def test_support_center_empty_state_is_translated(self):
        original_get_context_data = SupportSiteIndexView.get_context_data

        def empty_context(view, **kwargs):
            context = original_get_context_data(view, **kwargs)
            context['support_links'] = []
            return context

        with patch.object(SupportSiteIndexView, 'get_context_data', empty_context):
            for language, message in (
                ('en', 'Support content is not available at the moment.'),
                ('bg', 'В момента няма налична информация за поддръжка.'),
            ):
                with self.subTest(language=language), override(language):
                    self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                    response = self.client.get(reverse('site-support-index'), secure=True)

                    self.assertContains(
                        response,
                        f'<p class="support-empty">{message}</p>',
                        html=True,
                    )
                    self.assertNotContains(response, 'class="support-card"')


class InquiryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.customer = user_model.objects.create_user(
            username='inquiry_customer',
            email='customer@example.com',
            password='test-strong-password',
        )
        cls.superuser = user_model.objects.create_superuser(
            username='inquiry_admin',
            email='admin@example.com',
            password='test-strong-password',
        )

    def assert_inquiry_submission(self, email, message, language, success_message):
        with override(language):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            url = reverse('inquiry')
            response = self.client.post(
                url, {'email': email, 'message': message}, secure=True
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.url, url)
            self.assertTrue(Inquiry.objects.filter(email=email, message=message).exists())

            response = self.client.get(response.url, secure=True)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, success_message)
            self.assertFalse(response.context['form'].is_bound)
            self.assertFalse(response.context['form']['email'].value())
            self.assertFalse(response.context['form']['message'].value())

            # Refreshing the successful GET cannot submit the form again.
            count = Inquiry.objects.count()
            response = self.client.get(url, secure=True)
            self.assertNotContains(response, success_message)
            self.assertEqual(Inquiry.objects.count(), count)

    def test_guest_can_submit_inquiry_english(self):
        self.assert_inquiry_submission(
            'guest@example.com',
            'A guest inquiry.',
            'en',
            'Your inquiry has been submitted successfully.',
        )
        self.assertEqual(Inquiry.objects.count(), 1)

    def test_registered_customer_can_submit_inquiry_bulgarian(self):
        self.client.force_login(self.customer)
        self.assert_inquiry_submission(
            self.customer.email,
            'Тестово запитване.',
            'bg',
            'Вашето запитване беше изпратено успешно.',
        )
        self.assertEqual(Inquiry.objects.count(), 1)

    def test_invalid_email_does_not_create_inquiry(self):
        response = self.client.post(
            reverse('inquiry'),
            {'email': 'not-an-email', 'message': 'Hello'},
            secure=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('email', response.context['form'].errors)
        self.assertEqual(Inquiry.objects.count(), 0)

    def test_empty_message_does_not_create_inquiry(self):
        response = self.client.post(
            reverse('inquiry'),
            {'email': 'guest@example.com', 'message': '   '},
            secure=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('message', response.context['form'].errors)
        self.assertEqual(Inquiry.objects.count(), 0)

    def test_form_localization(self):
        cases = (
            ('en', 'Send an Inquiry', 'Email', 'Your Email', 'Message',
             'Your message...', 'Submit Inquiry', '← Back to Support Center'),
            ('bg', 'Изпрати запитване', 'Имейл', 'Вашият имейл', 'Съобщение',
             'Вашето съобщение...', 'Изпрати запитване', '← Обратно към Центъра за поддръжка'),
        )
        for language, title, email, email_placeholder, message, message_placeholder, button, back in cases:
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse('inquiry'), secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, 'site_support/inquiry_form.html')
                self.assertContains(response, f'<h1 class="inquiry-title">{title}</h1>', html=True)
                form = response.context['form']
                self.assertEqual(str(form.fields['email'].label), email)
                self.assertEqual(str(form.fields['email'].widget.attrs['placeholder']), email_placeholder)
                self.assertEqual(str(form.fields['message'].label), message)
                self.assertEqual(str(form.fields['message'].widget.attrs['placeholder']), message_placeholder)
                self.assertContains(response, f'<button type="submit" class="inquiry-submit-btn">{button}</button>', html=True)
                self.assertContains(response, back)

    def test_guest_cannot_access_list_or_details(self):
        inquiry = Inquiry.objects.create(email='guest@example.com', message='Private inquiry')
        for url in (reverse('inquiry-list'), reverse('inquiry-detail', kwargs={'pk': inquiry.pk})):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url, secure=True).status_code, 404)

    def test_customer_cannot_access_list_or_details(self):
        self.client.force_login(self.customer)
        inquiry = Inquiry.objects.create(email=self.customer.email, message='Private inquiry')
        for url in (reverse('inquiry-list'), reverse('inquiry-detail', kwargs={'pk': inquiry.pk})):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url, secure=True).status_code, 404)

    def test_superuser_can_access_list_and_details(self):
        self.client.force_login(self.superuser)
        inquiry = Inquiry.objects.create(email='guest@example.com', message='Private inquiry')
        response = self.client.get(reverse('inquiry-list'), secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'site_support/inquiry_list.html')
        self.assertContains(response, inquiry.email)
        self.assertContains(response, reverse('inquiry-detail', kwargs={'pk': inquiry.pk}))
        self.assertContains(response, reverse('superuser_panel'))

        response = self.client.get(reverse('inquiry-detail', kwargs={'pk': inquiry.pk}), secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'site_support/inquiry_detail.html')
        self.assertEqual(response.context['inquiry'], inquiry)
        self.assertContains(response, inquiry.message)
        self.assertContains(response, reverse('inquiry-list'))
        self.assertNotContains(response, 'class="status-badge')
        self.assertNotContains(response, 'class="reply-btn"')

    def test_missing_inquiry_returns_404_for_superuser(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse('inquiry-detail', kwargs={'pk': 999999}), secure=True)
        self.assertEqual(response.status_code, 404)

    def test_list_order_and_pagination(self):
        self.client.force_login(self.superuser)
        inquiries = [
            Inquiry.objects.create(email=f'guest{i}@example.com', message=f'Inquiry {i}')
            for i in range(12)
        ]
        # Inquiries with equal creation times must still have a stable ordering.
        Inquiry.objects.all().update(created_at=timezone.now())
        expected_pks = [inquiry.pk for inquiry in reversed(inquiries)]
        url = reverse('inquiry-list')

        first_page = self.client.get(url, secure=True)
        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(first_page.context['paginator'].count, 12)
        self.assertEqual(first_page.context['paginator'].num_pages, 2)
        self.assertEqual(
            [inquiry.pk for inquiry in first_page.context['object_list']],
            expected_pks[:10],
        )
        self.assertContains(first_page, '?page=2')

        second_page = self.client.get(url, {'page': 2}, secure=True)
        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(
            [inquiry.pk for inquiry in second_page.context['object_list']],
            expected_pks[10:],
        )
        self.assertEqual(second_page.context['page_obj'].start_index(), 11)
        self.assertContains(second_page, '?page=1')

    def test_list_sorted_newest_first(self):
        self.client.force_login(self.superuser)
        older = Inquiry.objects.create(email='older@example.com', message='Older')
        newer = Inquiry.objects.create(email='newer@example.com', message='Newer')
        response = self.client.get(reverse('inquiry-list'), secure=True)
        self.assertEqual(list(response.context['object_list']), [newer, older])

    def test_list_and_details_localization(self):
        self.client.force_login(self.superuser)
        inquiry = Inquiry.objects.create(email='guest@example.com', message='Original message')
        for language, list_title, detail_title, message_label, date_label in (
            ('en', 'Customer Inquiries', 'Inquiry Details', 'Message', 'Date'),
            ('bg', 'Клиентски запитвания', 'Детайли на запитването', 'Съобщение', 'Дата'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse('inquiry-list'), secure=True)
                self.assertContains(response, f'<h1 class="inquiry-list-title">{list_title}</h1>', html=True)
                self.assertContains(response, f'<th scope="col">{message_label}</th>', html=True)
                self.assertContains(response, f'<th scope="col">{date_label}</th>', html=True)

                response = self.client.get(reverse('inquiry-detail', kwargs={'pk': inquiry.pk}), secure=True)
                self.assertContains(response, f'<h1 class="inquiry-detail-title">{detail_title}</h1>', html=True)
                self.assertContains(response, f'<span class="label">{message_label}:</span>', html=True)
                self.assertContains(response, inquiry.message)

    def test_empty_list_localization(self):
        self.client.force_login(self.superuser)
        for language, message in (
            ('en', 'There are no inquiries yet.'),
            ('bg', 'Все още няма запитвания.'),
        ):
            with self.subTest(language=language), override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse('inquiry-list'), secure=True)
                self.assertContains(response, f'<p class="inquiry-empty">{message}</p>', html=True)
                self.assertNotContains(response, 'class="inquiry-table"')

    def test_message_html_is_escaped_in_list_and_details(self):
        self.client.force_login(self.superuser)
        payload = '<script>alert("inquiry-test")</script>'
        inquiry = Inquiry.objects.create(email='guest@example.com', message=payload)
        for url in (reverse('inquiry-list'), reverse('inquiry-detail', kwargs={'pk': inquiry.pk})):
            with self.subTest(url=url):
                response = self.client.get(url, secure=True)
                self.assertContains(response, '&lt;script&gt;')
                self.assertNotContains(response, payload)


class InquiryAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.superuser = user_model.objects.create_superuser(
            username='inquiry_admin',
            email='admin@example.com',
            password='test-strong-password',
        )
        cls.staff = user_model.objects.create_user(
            username='inquiry_staff',
            email='staff@example.com',
            password='test-strong-password',
            is_staff=True,
        )
        cls.inquiry = Inquiry.objects.create(
            email='customer@example.com',
            message='Original customer message',
        )

    def test_model_registered_in_django_admin(self):
        self.assertTrue(admin.site.is_registered(Inquiry))

    def test_superuser_can_review_inquiry_in_admin(self):
        self.client.force_login(self.superuser)
        response = self.client.get(reverse('admin:site_support_inquiry_changelist'), secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.inquiry.email)

        url = reverse('admin:site_support_inquiry_change', args=[self.inquiry.pk])
        response = self.client.get(url, secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.inquiry.message)

    def test_admin_record_cannot_be_modified(self):
        self.client.force_login(self.superuser)
        url = reverse('admin:site_support_inquiry_change', args=[self.inquiry.pk])
        response = self.client.post(
            url,
            {'email': 'changed@example.com', 'message': 'Changed message'},
            secure=True,
        )
        self.assertEqual(response.status_code, 403)
        self.inquiry.refresh_from_db()
        self.assertEqual(self.inquiry.email, 'customer@example.com')
        self.assertEqual(self.inquiry.message, 'Original customer message')

    def test_admin_add_and_delete_are_disabled(self):
        self.client.force_login(self.superuser)
        add = self.client.get(reverse('admin:site_support_inquiry_add'), secure=True)
        delete = self.client.get(reverse('admin:site_support_inquiry_delete', args=[self.inquiry.pk]), secure=True)
        self.assertEqual(add.status_code, 403)
        self.assertEqual(delete.status_code, 403)
        self.assertTrue(Inquiry.objects.filter(pk=self.inquiry.pk).exists())

    def test_staff_is_not_allowed_to_review_inquiries_in_admin(self):
        self.client.force_login(self.staff)
        for url in (
            reverse('admin:site_support_inquiry_changelist'),
            reverse('admin:site_support_inquiry_change', args=[self.inquiry.pk]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url, secure=True).status_code, 403)
