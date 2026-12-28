from django import forms
from django.utils.translation import gettext, gettext_lazy


class BaseCheckoutForm(forms.Form):
    full_name = forms.CharField(label=gettext_lazy("Full name"), max_length=100, min_length=3)
    phone = forms.CharField(label=gettext_lazy("Phone"), max_length=20)

    def clean_phone(self):
        phone = self.cleaned_data["phone"]
        allowed = "+0123456789 "
        if any(ch not in allowed for ch in phone):
            raise forms.ValidationError(gettext("Invalid phone number format"))
        return phone


class DeliveryAddressChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.get_display_address


class CheckoutForm(forms.Form):
    delivery_address = DeliveryAddressChoiceField(
        label=gettext_lazy("Delivery Address"),
        queryset=None,
        empty_label=gettext_lazy("Select delivery address"),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)

        if user and getattr(user, "is_authenticated", False):
            self.fields["delivery_address"].queryset = user.addresses.all()
            if not self.is_bound and "delivery_address" not in self.initial:
                default_address = user.addresses.filter(is_default=True).first()
                if default_address is not None:
                    self.initial["delivery_address"] = default_address.pk


class GuestCheckoutForm(BaseCheckoutForm):
    email = forms.EmailField(label=gettext_lazy("Email"), max_length=254)
    address = forms.CharField(label=gettext_lazy("Address"), widget=forms.Textarea(attrs={
        'placeholder': gettext_lazy("Enter your delivery address"),
    }))