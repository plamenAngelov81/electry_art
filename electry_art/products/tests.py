
"""Regression tests for issue #25: property creation redirects."""

from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase
from django.db import IntegrityError, transaction, connections, close_old_connections
from django.contrib import admin
from django.utils.translation import override
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from electry_art.products.forms import ProductCreateForm, ProductEditForm, TypeCreateForm
from django.urls import reverse

from electry_art.products.models import Product, ProductColor, ProductMaterial, ProductType


class ProductPropertyCreationRedirectTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(
            username="issue25_admin", email="issue25@example.com", password="test-pass-25"
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_type_creation_saves_and_redirects(self):
        response = self.client.post(reverse("type create"), {"name": "Test type 25", "name_en": "Test Type 25", "name_bg": "Тестов тип 25"})
        self.assertRedirects(response, reverse("superuser_panel"), fetch_redirect_response=False)
        self.assertEqual(ProductType.objects.filter(name_en="Test Type 25").count(), 1)

    def test_material_creation_saves_and_redirects(self):
        response = self.client.post(reverse("material create"), {"name": "Test Material 25", "name_en": "Test Material 25", "name_bg": "Тестов материал 25"})
        self.assertRedirects(response, reverse("superuser_panel"), fetch_redirect_response=False)
        self.assertEqual(ProductMaterial.objects.filter(name_en="Test Material 25").count(), 1)

    def test_color_creation_saves_and_redirects(self):
        response = self.client.post(reverse("color create"), {"name": "Test color 25", "name_en": "Test Color 25", "name_bg": "Тестов цвят 25"})
        self.assertRedirects(response, reverse("superuser_panel"), fetch_redirect_response=False)
        self.assertEqual(ProductColor.objects.filter(name_en="Test Color 25").count(), 1)


def make_category(en='Icons', bg='Икони'):
    return ProductType.objects.create(name=en, name_en=en, name_bg=bg)


class ProductFixtureMixin:
    def prepare_products(self):
        self.category = make_category()
        self.material = ProductMaterial.objects.create(name='Pine', name_en='Pine', name_bg='Бор')
        self.color = ProductColor.objects.create(name='White', name_en='White', name_bg='Бял')

    def make_product(self, serial='TEST31001', **changes):
        data = dict(name='Saint George Icon', name_en='Saint George Icon',
                    name_bg='Икона Свети Георги', serial_number=serial,
                    type_id=self.category.pk, material_id=self.material.pk,
                    color_id=self.color.pk, size='200x300x20', weight='0.500',
                    price='15.00', product_image='tests/icon.png',
                    description_en='Test description', description_bg='Описание')
        data.update(changes)
        return Product.objects.create(**data)


class ProductSlugIssue31Tests(ProductFixtureMixin, TestCase):
    def setUp(self):
        self.prepare_products()

    def test_product_slug_contains_pk(self):
        p = self.make_product()
        self.assertEqual(p.slug, f'saint-george-icon-{p.pk}')
        p.refresh_from_db()
        self.assertEqual(p.slug, f'saint-george-icon-{p.pk}')

    def test_same_product_names_have_distinct_slugs(self):
        a = self.make_product()
        b = self.make_product('TEST31002', size='300x450x30')
        self.assertNotEqual(a.slug, b.slug)
        self.assertEqual(b.slug, f'saint-george-icon-{b.pk}')

    def test_product_slug_survives_edits(self):
        p = self.make_product()
        original = p.slug
        for field, value in [('name_en', 'New English Name'), ('name_bg', 'Ново име'),
                             ('serial_number', 'TEST31099'), ('slug', 'manual-change')]:
            with self.subTest(field=field):
                setattr(p, field, value)
                p.save()
                p.refresh_from_db()
                self.assertEqual(p.slug, original)
                if field != 'slug':
                    self.assertEqual(getattr(p, field), value)

    def test_duplicate_serial_rejected(self):
        self.make_product()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_product()

    def test_cyrillic_only_name_has_ascii_fallback(self):
        p = self.make_product(name='Икона', name_en='', name_bg='Икона')
        self.assertEqual(p.slug, f'product-{p.pk}')

    def test_long_name_slug_fits_field(self):
        p = self.make_product(name_en='a' * 300)
        self.assertLessEqual(len(p.slug), 255)
        self.assertTrue(p.slug.endswith(f'-{p.pk}'))

    def test_category_slug(self):
        self.assertEqual(self.category.slug, 'icons')

    def test_category_slug_survives_edits(self):
        self.category.name_en = 'Premium Icons'
        self.category.name_bg = 'Премиум икони'
        self.category.slug = 'manual-change'
        self.category.save()
        self.category.refresh_from_db()
        self.assertEqual(self.category.slug, 'icons')
        self.assertEqual(self.category.name_en, 'Premium Icons')

    def test_category_duplicate_names_rejected_by_db(self):
        for en, bg in [('Icons', 'Други'), ('icons', 'Други'), (' Icons ', 'Други'),
                       ('Other', 'Икони'), ('Other', 'икони'), ('Other', ' Икони ')]:
            with self.subTest(en=en, bg=bg):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    make_category(en, bg)

    def test_category_duplicate_names_rejected_by_form(self):
        for en, bg in [('icons', 'Други'), ('Other', 'икони')]:
            with self.subTest(en=en, bg=bg):
                form = TypeCreateForm(data=dict(name=en, name_en=en, name_bg=bg))
                self.assertFalse(form.is_valid())
                self.assertTrue(form.non_field_errors())

    def test_category_slug_collision(self):
        a = make_category('Wood Art', 'Дърво')
        b = make_category('Wood-Art', 'Изкуство')
        self.assertEqual(a.slug, 'wood-art')
        self.assertEqual(b.slug, f'wood-art--{b.pk}')

    def test_database_rejects_invalid_and_duplicate_slugs(self):
        a = self.make_product()
        b = self.make_product('TEST31002')
        for model, pk, values in [(Product, b.pk, ['', 'кирилица', a.slug]),
                                  (ProductType, self.category.pk, ['', 'кирилица'])]:
            for value in values:
                with self.subTest(model=model.__name__, value=value):
                    with self.assertRaises(IntegrityError), transaction.atomic():
                        model.objects.filter(pk=pk).update(slug=value)

    def test_slug_not_editable_in_forms_or_admin(self):
        for form in (ProductCreateForm, ProductEditForm, TypeCreateForm):
            self.assertNotIn('slug', form().fields)
        for model in (Product, ProductType):
            self.assertFalse(model._meta.get_field('slug').editable)
            self.assertIn('slug', admin.site._registry[model].readonly_fields)

    def test_product_urls_survive_rename_in_both_languages(self):
        p = self.make_product()
        for language in ('en', 'bg'):
            with self.subTest(language=language), override(language):
                url = reverse('product details', kwargs={'slug': p.slug})
                self.assertEqual(self.client.get(url).status_code, 200)
                p.name_en = 'Renamed Icon'
                p.name_bg = 'Преименувана икона'
                p.save()
                self.assertEqual(self.client.get(url).status_code, 200)


class ProductSlugConcurrencyIssue31Tests(ProductFixtureMixin, TransactionTestCase):
    def setUp(self):
        self.prepare_products()

    def run_pair(self, operation):
        barrier = Barrier(2)

        def worker(index):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return operation(index)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker, i) for i in range(2)]
            return [f.result(timeout=30) for f in futures]

    def test_concurrent_products_have_distinct_slugs(self):
        slugs = self.run_pair(lambda i: self.make_product(f'RACE3100{i}').slug)
        self.assertEqual(len(set(slugs)), 2)
        self.assertEqual(Product.objects.filter(serial_number__startswith='RACE31').count(), 2)

    def test_concurrent_duplicate_categories_only_one_succeeds(self):
        def create(index):
            try:
                make_category('Race Category', 'Конкурентна категория')
                return True
            except IntegrityError:
                return False
        self.assertCountEqual(self.run_pair(create), [True, False])
        self.assertEqual(ProductType.objects.filter(name_en='Race Category').count(), 1)

    def test_concurrent_category_slug_collision(self):
        names = [('Race Art', 'Първа'), ('Race-Art', 'Втора')]
        slugs = self.run_pair(lambda i: make_category(*names[i]).slug)
        self.assertEqual(len(set(slugs)), 2)
        self.assertIn('race-art', slugs)
        self.assertTrue(any(s.startswith('race-art--') for s in slugs))


class ProductPropertyProtectedDeleteTests(ProductFixtureMixin, TestCase):
    def setUp(self):
        self.prepare_products()
        self.product = self.make_product()
        self.admin = get_user_model().objects.create_superuser(
            username='props_delete_admin', email='props_delete@example.com',
            password='test-pass-props'
        )
        self.client.force_login(self.admin)

    def assert_protected_property(self, route, obj, field):
        expected = {
            'en': 'This property cannot be deleted because it is used by one or more products.',
            'bg': 'Характеристиката не може да бъде изтрита, тъй като се използва от един или повече продукти.',
        }
        for language, message in expected.items():
            with self.subTest(language=language), override(language):
                response = self.client.post(reverse(route, kwargs={'pk': obj.pk}), follow=True)
                self.assertRedirects(response, reverse('props list'))
                self.assertContains(response, message)
                self.assertTrue(type(obj).objects.filter(pk=obj.pk).exists())
                self.product.refresh_from_db()
                self.assertEqual(getattr(self.product, field), obj.pk)

    def test_used_type_cannot_be_deleted(self):
        self.assert_protected_property('type delete', self.category, 'type_id')

    def test_used_color_cannot_be_deleted(self):
        self.assert_protected_property('color delete', self.color, 'color_id')

    def test_used_material_cannot_be_deleted(self):
        self.assert_protected_property('material delete', self.material, 'material_id')


class ProductPhotoTests(ProductFixtureMixin, TestCase):
    def setUp(self):
        from electry_art.products.models import ProductPhoto
        self.prepare_products()
        self.product = self.make_product()
        self.other = self.make_product('PHOTO-OTHER')
        self.photo = ProductPhoto.objects.create(
            product=self.product, photo_name='Front', product_image='tests/front.png'
        )
        self.admin = get_user_model().objects.create_superuser(
            username='photo_admin', email='photo@example.com', password='test-photo'
        )

    def photo_url(self, route, product=None):
        return reverse(route, kwargs={'product_pk': (product or self.product).pk,
                                      'pk': self.photo.pk})

    def test_photo_details_requires_superuser(self):
        self.assertEqual(self.client.get(self.photo_url('photo details')).status_code, 404)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.photo_url('photo details')).status_code, 200)

    def test_mismatched_product_rejected(self):
        self.client.force_login(self.admin)
        for route in ('photo details', 'photo edit', 'photo delete'):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(self.photo_url(route, self.other)).status_code, 404)
        for route in ('photo edit', 'photo delete'):
            self.assertEqual(self.client.post(self.photo_url(route, self.other)).status_code, 404)
        self.photo.refresh_from_db()

    def test_create_requires_image(self):
        from electry_art.products.forms import PhotoCreateForm
        form = PhotoCreateForm(data={'photo_name': 'Front', 'product': self.product.pk})
        self.assertFalse(form.is_valid())
        self.assertIn('product_image', form.errors)

    def test_edit_retains_image(self):
        self.client.force_login(self.admin)
        response = self.client.post(self.photo_url('photo edit'), {'photo_name': 'New front'})
        self.assertRedirects(response, reverse('product details', kwargs={'slug': self.product.slug}), fetch_redirect_response=False)
        self.photo.refresh_from_db()
        self.assertEqual(self.photo.photo_name, 'New front')
        self.assertEqual(self.photo.product_image.name, 'tests/front.png')

    def test_delete_preserves_physical_file(self):
        from tempfile import TemporaryDirectory
        from django.core.files.base import ContentFile
        from django.test import override_settings
        from electry_art.products.models import ProductPhoto
        self.client.force_login(self.admin)
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            self.photo.product_image.save('front.png', ContentFile(b'test file'))
            storage = self.photo.product_image.storage
            name = self.photo.product_image.name
            response = self.client.post(self.photo_url('photo delete'))
            self.assertRedirects(response, reverse('product details', kwargs={'slug': self.product.slug}), fetch_redirect_response=False)
            self.assertFalse(ProductPhoto.objects.filter(pk=self.photo.pk).exists())
            self.assertTrue(storage.exists(name))


class ProductCategorySlugRoutingTests(ProductFixtureMixin, TestCase):
    def setUp(self):
        self.prepare_products()
        self.product = self.make_product()
        self.other_category = make_category('Other category', 'Друга категория')
        self.other_product = self.make_product('OTHER-CATEGORY-44', type_id=self.other_category.pk)

    def test_category_slug_lists_only_its_products_in_both_languages(self):
        for language in ('en', 'bg'):
            with self.subTest(language=language), override(language):
                url = reverse('product category', kwargs={'type_slug': self.category.slug})
                response = self.client.get(url, secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['current_type'].pk, self.category.pk)
                self.assertEqual([product.pk for product in response.context['products']], [self.product.pk])

    def test_category_url_survives_rename_in_both_languages(self):
        original_slug = self.category.slug
        self.category.name_en = 'Renamed icons'
        self.category.name_bg = 'Преименувани икони'
        self.category.save()
        self.category.refresh_from_db()
        self.assertEqual(self.category.slug, original_slug)
        for language in ('en', 'bg'):
            with self.subTest(language=language), override(language):
                response = self.client.get(reverse('product category', kwargs={'type_slug': original_slug}), secure=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['current_type'].pk, self.category.pk)
                self.assertEqual([product.pk for product in response.context['products']], [self.product.pk])

    def test_unknown_category_slug_returns_404(self):
        with override('en'):
            url = reverse('product category', kwargs={'type_slug': 'not-an-existing-category-44'})
            self.assertEqual(self.client.get(url, secure=True).status_code, 404)

    def test_legacy_category_name_route_is_retired(self):
        from django.urls import NoReverseMatch
        with override('en'):
            with self.assertRaises(NoReverseMatch):
                reverse('product category legacy', kwargs={'category': 'Other category'})
            self.assertEqual(self.client.get('/en/products/category/Other%20category/', secure=True).status_code, 404)
            self.assertEqual(self.client.get('/en/products/category/Icons/', secure=True).status_code, 404)

    def test_legacy_product_detail_redirect_is_preserved(self):
        for language in ('en', 'bg'):
            with self.subTest(language=language), override(language):
                url = reverse('product details legacy', kwargs={'pk': self.product.pk})
                target = reverse('product details', kwargs={'slug': self.product.slug})
                self.assertRedirects(self.client.get(url, secure=True), target, status_code=301, fetch_redirect_response=False)
