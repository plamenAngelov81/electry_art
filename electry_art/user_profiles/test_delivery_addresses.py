"""Issue #40 H.4: address management, localization, and checkout integration."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils.translation import override

from electry_art.cart.models import Cart, CartItem
from electry_art.orders.forms import CheckoutForm
from electry_art.orders.models import Order
from electry_art.products.models import Product, ProductColor, ProductMaterial, ProductType
from electry_art.user_profiles.forms import AddressForm
from electry_art.user_profiles.models import Address


User = get_user_model()


class DeliveryAddressBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="address_customer", email="address-customer@example.com",
            password="Delivery-Test-42!",
        )
        cls.other = User.objects.create_user(
            username="address_other", email="address-other@example.com",
            password="Delivery-Test-42!",
        )

    def setUp(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        self.client.force_login(self.user)
        self.payload = {
            "country": "Bulgaria",
            "town": "Gabrovo",
            "address": "Example Street 10",
            "phone_num": "+359 88 123 4567",
            "courier_company": "",
            "courier_office": "",
        }

    def make_address(self, user=None, **changes):
        return Address.objects.create(user=user or self.user, **{**self.payload, **changes})

    def add(self, url=None, **changes):
        return self.client.post(
            url or reverse("address_add"), {**self.payload, **changes}, secure=True
        )

    def edit(self, instance, **changes):
        return self.client.post(
            reverse("address edit", args=[instance.pk]), {**self.payload, **changes}, secure=True
        )

    def delete_address(self, address):
        return self.client.post(reverse("address delete", args=[address.pk]), secure=True)

    def checkout_add_url(self):
        return f"{reverse('address_add')}?from=checkout"

    def assert_form_error_code(self, form, field, code):
        self.assertIn(field, form.errors)
        self.assertIn(code, [error.code for error in form.errors.as_data()[field]])


class DeliveryAddressValidationTests(DeliveryAddressBase):
    def test_street_address_is_valid(self):
        form = AddressForm(data=self.payload)
        self.assertTrue(form.is_valid(), form.errors)

    def test_courier_office_address_is_valid(self):
        form = AddressForm(data={
            **self.payload, "address": "", "courier_company": "Econt",
            "courier_office": "Gabrovo Center",
        })
        self.assertTrue(form.is_valid(), form.errors)

    def test_model_rejects_both_delivery_destinations(self):
        address = Address(user=self.user, **{
            **self.payload, "courier_company": "Econt", "courier_office": "Center",
        })
        with self.assertRaises(ValidationError) as error:
            address.full_clean()
        self.assertEqual(error.exception.error_dict["address"][0].code, "multiple_destinations")

    def test_form_rejects_both_delivery_destinations(self):
        response = self.add(courier_company="Econt", courier_office="Center")
        self.assertEqual(response.status_code, 200)
        self.assert_form_error_code(response.context["form"], "address", "multiple_destinations")
        self.assertFalse(self.user.addresses.exists())

    def test_form_rejects_missing_delivery_destination(self):
        response = self.add(address="")
        self.assertEqual(response.status_code, 200)
        self.assert_form_error_code(response.context["form"], "address", "missing_destination")

    def test_courier_company_without_office_is_rejected_even_with_street(self):
        response = self.add(courier_company="Econt")
        self.assertEqual(response.status_code, 200)
        self.assert_form_error_code(response.context["form"], "courier_office", "incomplete_courier")
        self.assertFalse(self.user.addresses.exists())

    def test_courier_office_without_company_is_rejected(self):
        response = self.add(address="", courier_office="Center")
        self.assertEqual(response.status_code, 200)
        self.assert_form_error_code(response.context["form"], "courier_company", "incomplete_courier")

    def test_valid_local_and_international_phone_numbers(self):
        for phone in ("0888123456", "+359 88 123 4567", "+359881234567"):
            with self.subTest(phone=phone):
                form = AddressForm(data={**self.payload, "phone_num": phone})
                self.assertTrue(form.is_valid(), form.errors)

    def test_rejects_invalid_phone_characters_and_numbers_without_digits(self):
        for phone in ("abcdefghij", "0888-123456", "(0888)123456", "++++++++++"):
            with self.subTest(phone=phone):
                form = AddressForm(data={**self.payload, "phone_num": phone})
                self.assertFalse(form.is_valid())
                self.assert_form_error_code(form, "phone_num", "invalid_phone")

    def test_phone_length_validators_are_preserved(self):
        for phone, code in (("012345678", "min_length"), ("1" * 21, "max_length")):
            with self.subTest(code=code):
                form = AddressForm(data={**self.payload, "phone_num": phone})
                self.assertFalse(form.is_valid())
                self.assert_form_error_code(form, "phone_num", code)

    def test_required_fields_remain_required(self):
        for field in ("country", "town", "phone_num"):
            with self.subTest(field=field):
                form = AddressForm(data={**self.payload, field: ""})
                self.assertFalse(form.is_valid())
                self.assert_form_error_code(form, field, "required")

    def test_model_phone_validation_rejects_invalid_direct_full_clean(self):
        for phone in ("not-a-phone", " " * 10):
            with self.subTest(phone=phone):
                address = Address(user=self.user, **{**self.payload, "phone_num": phone})
                with self.assertRaises(ValidationError) as error:
                    address.full_clean()
                self.assertEqual(error.exception.error_dict["phone_num"][0].code, "invalid_phone")

    def test_form_error_messages_are_localized(self):
        for language, expected in (
            ("en", (
                "Choose either a street address or a courier office, not both.",
                "Invalid phone number format",
            )),
            ("bg", (
                "Изберете или адрес на улица, или офис на куриер, но не и двете.",
                "Невалиден формат на телефонния номер",
            )),
        ):
            with self.subTest(language=language), override(language):
                form = AddressForm(data={
                    **self.payload, "courier_company": "Econt", "courier_office": "Center",
                    "phone_num": "abcdefghij",
                })
                self.assertFalse(form.is_valid())
                self.assertIn(expected[0], form.errors["address"])
                self.assertIn(expected[1], form.errors["phone_num"])

    def test_form_widgets_and_help_text_are_localized(self):
        for language, expected in (
            ("en", ("Country", "Enter country", "Enter both the courier company and the office.")),
            ("bg", ("Държава", "Въведете държава", "Въведете както куриерската фирма, така и офиса.")),
        ):
            with self.subTest(language=language), override(language):
                form = AddressForm()
                self.assertEqual(str(form.fields["country"].label), expected[0])
                self.assertEqual(str(form.fields["country"].widget.attrs["placeholder"]), expected[1])
                self.assertEqual(str(form.fields["courier_office"].help_text), expected[2])
                self.assertEqual(form.fields["phone_num"].widget.input_type, "tel")


class DeliveryAddressManagementTests(DeliveryAddressBase):
    def test_profile_create_redirect_and_success_message(self):
        response = self.add()
        self.assertRedirects(response, reverse("account_details"), fetch_redirect_response=False)
        response = self.client.get(reverse("account_details"), secure=True)
        self.assertContains(response, "Delivery address added successfully.")
        self.assertEqual(self.user.addresses.count(), 1)

    def test_edit_redirect_and_success_message(self):
        address = self.make_address(is_default=True)
        response = self.edit(address, address="New Street 20", is_default="on")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("account_details"))
        address.refresh_from_db()
        self.assertEqual(address.address, "New Street 20")
        self.assertTrue(address.is_default)
        self.assertContains(
            self.client.get(reverse("account_details"), secure=True),
            "Delivery address updated successfully.",
        )

    def test_delete_redirect_and_success_message(self):
        address = self.make_address()
        response = self.delete_address(address)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("account_details"))
        self.assertFalse(Address.objects.filter(pk=address.pk).exists())
        self.assertContains(
            self.client.get(reverse("account_details"), secure=True),
            "Delivery address deleted successfully.",
        )

    def test_invalid_edit_does_not_change_address_or_default(self):
        address = self.make_address(is_default=True)
        response = self.edit(address, phone_num="not-a-phone")
        self.assertEqual(response.status_code, 200)
        address.refresh_from_db()
        self.assertEqual(address.phone_num, self.payload["phone_num"])
        self.assertTrue(address.is_default)

    def test_selecting_default_during_edit_unsets_old_default(self):
        first = self.make_address(is_default=True)
        second = self.make_address(address="Second Street 20")
        response = self.edit(second, address=second.address, is_default="on")
        self.assertEqual(response.status_code, 302)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(first.is_default)
        self.assertTrue(second.is_default)

    def test_unchecking_default_leaves_no_default(self):
        default = self.make_address(is_default=True)
        other = self.make_address(address="Second Street 20")
        response = self.edit(default)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.user.addresses.filter(is_default=True).exists())
        self.assertTrue(Address.objects.filter(pk=other.pk).exists())

    def test_adding_after_deleting_every_address_sets_first_default_again(self):
        self.delete_address(self.make_address(is_default=True))
        self.assertEqual(self.add().status_code, 302)
        self.assertTrue(self.user.addresses.get().is_default)

    def test_deleting_default_does_not_promote_other_address(self):
        default = self.make_address(is_default=True)
        other = self.make_address(address="Second Street 20")
        self.assertEqual(self.delete_address(default).status_code, 302)
        other.refresh_from_db()
        self.assertFalse(other.is_default)

    def test_anonymous_cannot_open_or_post_any_address_page(self):
        address = self.make_address()
        self.client.logout()
        for path in (
            reverse("address_add"),
            reverse("address edit", args=[address.pk]),
            reverse("address delete", args=[address.pk]),
        ):
            for method in ("get", "post"):
                with self.subTest(path=path, method=method):
                    response = getattr(self.client, method)(path, secure=True)
                    self.assertEqual(response.status_code, 302)
                    location = urlsplit(response.url)
                    self.assertEqual(location.path, reverse("account_login"))
                    self.assertEqual(parse_qs(location.query).get("next"), [path])
        self.assertTrue(Address.objects.filter(pk=address.pk).exists())

    def test_other_users_addresses_cannot_be_read_edited_or_deleted(self):
        other_address = self.make_address(user=self.other, is_default=True)
        for route in ("address edit", "address delete"):
            path = reverse(route, args=[other_address.pk])
            self.assertEqual(self.client.get(path, secure=True).status_code, 404)
            self.assertEqual(self.client.post(path, self.payload, secure=True).status_code, 404)
        other_address.refresh_from_db()
        self.assertEqual(other_address.address, self.payload["address"])
        self.assertTrue(other_address.is_default)

    def test_delete_confirmation_get_and_http_delete_do_not_delete(self):
        address = self.make_address()
        path = reverse("address delete", args=[address.pk])
        self.assertEqual(self.client.get(path, secure=True).status_code, 200)
        self.assertEqual(self.client.delete(path, secure=True).status_code, 405)
        self.assertTrue(Address.objects.filter(pk=address.pk).exists())

    def test_all_address_pages_have_localized_breadcrumbs_and_cancel(self):
        address = self.make_address()
        for language, titles in (
            ("en", ("Add Delivery Address", "Edit Delivery Address", "Delete Address")),
            ("bg", ("Добавяне на адрес за доставка", "Редактиране на адрес за доставка", "Изтриване на адрес")),
        ):
            with self.subTest(language=language), override(language):
                paths = (
                    reverse("address_add"),
                    reverse("address edit", args=[address.pk]),
                    reverse("address delete", args=[address.pk]),
                )
                for path, title in zip(paths, titles):
                    response = self.client.get(path, secure=True)
                    self.assertContains(response, title)
                    self.assertContains(response, "css/users/address_management.css")
                    self.assertEqual(
                        [str(item["title"]) for item in response.context["breadcrumbs"]][-1], title
                    )
                    self.assertEqual(str(response.context["cancel_url"]), reverse("account_details"))

    def test_courier_office_is_localized_without_changing_canonical_address(self):
        address = self.make_address(address="", courier_company="Econt", courier_office="Center")
        for language, label in (("en", "office"), ("bg", "офис")):
            with self.subTest(language=language), override(language):
                self.assertEqual(address.get_display_address, f"Bulgaria, Gabrovo, Econt {label}: Center")
                self.assertEqual(address.get_full_address, "Bulgaria, Gabrovo, Econt office: Center")
                response = self.client.get(reverse("address delete", args=[address.pk]), secure=True)
                self.assertContains(response, f"Econt {label}: Center")

    def test_success_message_is_localized_in_bulgarian(self):
        with override("bg"):
            response = self.add()
            self.assertEqual(response.url, reverse("account_details"))
            response = self.client.get(reverse("account_details"), secure=True)
            self.assertContains(response, "Адресът за доставка е добавен успешно.")

    def test_address_changes_are_audited_after_commit_without_personal_details(self):
        with self.assertLogs("electryart.audit", level="INFO") as logs:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.add()
            self.assertEqual(response.status_code, 302)
            address = self.user.addresses.get()
            address_id = address.pk
            with self.captureOnCommitCallbacks(execute=True):
                response = self.edit(address, address="New Street 20")
            self.assertEqual(response.status_code, 302)
            with self.captureOnCommitCallbacks(execute=True):
                response = self.delete_address(address)
            self.assertEqual(response.status_code, 302)
        output = "\n".join(logs.output)
        for event in ("ADDRESS_CREATED", "ADDRESS_UPDATED", "ADDRESS_DELETED"):
            self.assertIn(f"{event} user_id={self.user.pk} address_id={address_id} ip=", output)
        for private_data in (self.payload["address"], self.payload["phone_num"], "New Street 20"):
            self.assertNotIn(private_data, output)

    def test_invalid_submission_does_not_emit_success_audit_log(self):
        with patch("electry_art.user_profiles.views.audit_logger.info") as log:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.add(phone_num="not-a-phone")
            self.assertEqual(response.status_code, 200)
            log.assert_not_called()


class DeliveryAddressCheckoutTests(DeliveryAddressBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        product_type = ProductType.objects.create(name="Decorations")
        material = ProductMaterial.objects.create(name="Wood")
        color = ProductColor.objects.create(name="Brown")
        product = Product.objects.create(
            name="Delivery Test Product", serial_number="H4-ADDRESS-TEST",
            product_image="test_images/product.jpg", type=product_type,
            material=material, color=color, size="10x10 cm", weight="0.250",
            price=Decimal("12.50"), is_available=True,
        )
        cart = Cart.objects.create(user=cls.user)
        CartItem.objects.create(cart=cart, product=product, quantity=1)

    def test_checkout_get_and_post_without_address_redirect_to_checkout_address_form(self):
        for method in ("get", "post"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(reverse("checkout"), secure=True)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, self.checkout_add_url())

    def test_checkout_add_address_link_preserves_origin(self):
        self.make_address()
        response = self.client.get(reverse("checkout"), secure=True)
        self.assertContains(response, f'href="{self.checkout_add_url()}"')

    def test_create_from_checkout_returns_to_checkout_and_shows_message(self):
        response = self.add(self.checkout_add_url())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("checkout"))
        address = self.user.addresses.get()
        self.assertTrue(address.is_default)
        checkout = self.client.get(reverse("checkout"), secure=True)
        self.assertContains(checkout, "Delivery address added successfully.")
        self.assertEqual(checkout.context["form"].initial["delivery_address"], address.pk)

    def test_checkout_cancel_returns_to_cart_before_first_address(self):
        response = self.client.get(self.checkout_add_url(), secure=True)
        self.assertEqual(str(response.context["cancel_url"]), reverse("cart_view"))
        self.assertContains(response, f'href="{reverse("cart_view")}"')

    def test_checkout_cancel_returns_to_checkout_if_address_exists(self):
        self.make_address()
        response = self.client.get(self.checkout_add_url(), secure=True)
        self.assertEqual(str(response.context["cancel_url"]), reverse("checkout"))
        self.assertEqual(str(response.context["breadcrumbs"][-2]["title"]), "Checkout")

    def test_invalid_checkout_address_submission_preserves_origin(self):
        response = self.add(self.checkout_add_url(), address="")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(str(response.context["cancel_url"]), reverse("cart_view"))
        response = self.add(self.checkout_add_url())
        self.assertEqual(response.url, reverse("checkout"))

    def test_unrecognized_return_target_cannot_redirect_externally(self):
        response = self.add(f"{reverse('address_add')}?from=https://example.com&next=https://example.com")
        self.assertEqual(response.url, reverse("account_details"))

    def test_checkout_default_selected_even_when_not_most_recent(self):
        first = self.make_address(is_default=True)
        second = self.make_address(address="Second Street 20")
        response = self.client.get(reverse("checkout"), secure=True)
        form = response.context["form"]
        self.assertEqual(form.initial["delivery_address"], first.pk)
        self.assertEqual(form["delivery_address"].value(), first.pk)
        self.assertEqual(list(form.fields["delivery_address"].queryset), [first, second])
        self.assertContains(response, f'value="{first.pk}" selected')

    def test_checkout_without_default_keeps_empty_selection(self):
        self.make_address()
        form = CheckoutForm(user=self.user)
        self.assertIsNone(form["delivery_address"].value())
        self.assertNotIn("delivery_address", form.initial)

    def test_bound_checkout_form_respects_explicit_non_default_selection(self):
        self.make_address(is_default=True)
        second = self.make_address(address="Second Street 20")
        form = CheckoutForm(data={"delivery_address": second.pk}, user=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["delivery_address"], second)

    def test_bound_checkout_form_requires_explicit_submission_even_with_default(self):
        self.make_address(is_default=True)
        form = CheckoutForm(data={}, user=self.user)
        self.assertFalse(form.is_valid())
        self.assert_form_error_code(form, "delivery_address", "required")

    def test_checkout_cannot_select_another_users_address(self):
        self.make_address(is_default=True)
        other_address = self.make_address(user=self.other, is_default=True)
        form = CheckoutForm(data={"delivery_address": other_address.pk}, user=self.user)
        self.assertFalse(form.is_valid())
        self.assert_form_error_code(form, "delivery_address", "invalid_choice")
        self.assertNotIn(other_address, form.fields["delivery_address"].queryset)

    def test_checkout_localizes_courier_office_choice(self):
        self.make_address(address="", courier_company="Econt", courier_office="Center")
        with override("bg"):
            response = self.client.get(reverse("checkout"), secure=True)
            self.assertContains(response, "Econt офис: Center")

    def test_checkout_add_redirect_preserves_bulgarian_language(self):
        with override("bg"):
            response = self.add(self.checkout_add_url())
            self.assertEqual(response.url, reverse("checkout"))
            self.assertTrue(response.url.startswith("/bg/"))

    @patch("electry_art.orders.views.stripe.checkout.Session.create")
    def test_existing_order_keeps_address_snapshot_after_edit_and_delete(self, mock_create):
        mock_create.return_value = SimpleNamespace(
            id="cs_test_h4_address", url="https://checkout.stripe.com/test-h4-address"
        )
        address = self.make_address(address="", courier_company="Econt", courier_office="Center")
        response = self.client.post(
            reverse("checkout"), {"delivery_address": address.pk}, secure=True
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, mock_create.return_value.url)
        order = Order.objects.get(user=self.user)
        expected_address = address.get_full_address
        expected_phone = address.phone_num
        self.assertEqual(order.address, expected_address)
        self.assertEqual(order.phone, expected_phone)

        self.assertEqual(self.edit(address, address="New Street 20", phone_num="0888999999").status_code, 302)
        self.assertEqual(self.delete_address(address).status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.address, expected_address)
        self.assertEqual(order.phone, expected_phone)
