# from django.contrib.auth import get_user_model
# from django.contrib.auth.forms import AuthenticationForm, UserCreationForm, UsernameField
# from django import forms
# from django.utils.translation import gettext_lazy
# from electry_art.user_profiles.models import Address
#
# UserModel = get_user_model()
#
#
# class CreateProfileForm(UserCreationForm):
#     class Meta:
#         model = UserModel
#         fields = ['username', 'email', 'first_name', 'last_name']
#         field_classes = {
#             'username': UsernameField,
#         }
#         labels = {
#             'username': gettext_lazy("Username"),
#             'email': gettext_lazy("Email"),
#             'first_name': gettext_lazy("First name (optional)"),
#             'last_name': gettext_lazy("Last name (optional)"),
#         }
#         widgets = {
#             'username': forms.TextInput(attrs={
#                 'placeholder': gettext_lazy("Enter username"),
#                 'autocomplete': 'username',
#                 'autocapitalize': 'none',
#             }),
#             'email': forms.EmailInput(attrs={
#                 'placeholder': gettext_lazy("Enter email"),
#                 'autocomplete': 'email',
#             }),
#             'first_name': forms.TextInput(attrs={
#                 'placeholder': gettext_lazy("Enter first name"),
#                 'autocomplete': 'given-name',
#             }),
#             'last_name': forms.TextInput(attrs={
#                 'placeholder': gettext_lazy("Enter last name"),
#                 'autocomplete': 'family-name',
#             }),
#         }
#
#     def __init__(self, *args, **kwargs):
#         super().__init__(*args, **kwargs)
#         # Keep Django's password fields, help text, validators and strip=False.
#         self.fields['password1'].label = gettext_lazy("Password")
#         self.fields['password1'].widget.attrs.update({
#             'placeholder': gettext_lazy("Enter password"),
#             'autocomplete': 'new-password',
#         })
#         self.fields['password2'].label = gettext_lazy("Confirm password")
#         self.fields['password2'].widget.attrs.update({
#             'placeholder': gettext_lazy("Confirm password"),
#             'autocomplete': 'new-password',
#         })
#
#     def clean_username(self):
#         try:
#             return super().clean_username()
#         except forms.ValidationError as error:
#             if getattr(error, 'code', None) != 'unique':
#                 raise
#             raise forms.ValidationError(
#                 gettext_lazy("An account with this username already exists."),
#                 code='unique',
#             ) from error
#
#     def clean_email(self):
#         email = self.cleaned_data['email']
#         if UserModel.objects.filter(email__iexact=email).exists():
#             raise forms.ValidationError(
#                 gettext_lazy("An account with this email already exists."),
#                 code='duplicate_email',
#             )
#         return email
#
#
# class AccountLoginForm(AuthenticationForm):
#     error_messages = {
#         **AuthenticationForm.error_messages,
#         'invalid_login': gettext_lazy("Invalid username or password."),
#     }
#
#     def __init__(self, *args, **kwargs):
#         super().__init__(*args, **kwargs)
#         # Retain Django's AuthenticationForm validation and authenticate().
#         self.fields['username'].label = gettext_lazy("Username")
#         self.fields['username'].widget.attrs.update({
#             'placeholder': gettext_lazy("Enter username"),
#             'autocomplete': 'username',
#         })
#         self.fields['password'].label = gettext_lazy("Password")
#         self.fields['password'].widget.attrs.update({
#             'placeholder': gettext_lazy("Enter password"),
#             'autocomplete': 'current-password',
#         })
#
#
# class AddressForm(forms.ModelForm):
#     class Meta:
#         model = Address
#         fields = (
#             'country', 'town', 'address', 'phone_num',
#             'courier_company', 'courier_office', 'is_default',
#         )

from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm, UsernameField
from django import forms
from django.utils.translation import gettext_lazy
from electry_art.user_profiles.models import Address

UserModel = get_user_model()


class CreateProfileForm(UserCreationForm):
    class Meta:
        model = UserModel
        fields = ['username', 'email', 'first_name', 'last_name']
        field_classes = {
            'username': UsernameField,
        }
        labels = {
            'username': gettext_lazy("Username"),
            'email': gettext_lazy("Email"),
            'first_name': gettext_lazy("First name (optional)"),
            'last_name': gettext_lazy("Last name (optional)"),
        }
        error_messages = {
            'username': {
                'unique': gettext_lazy("An account with this username already exists."),
            },
        }
        widgets = {
            'username': forms.TextInput(attrs={
                'placeholder': gettext_lazy("Enter username"),
                'autocomplete': 'username',
                'autocapitalize': 'none',
            }),
            'email': forms.EmailInput(attrs={
                'placeholder': gettext_lazy("Enter email"),
                'autocomplete': 'email',
            }),
            'first_name': forms.TextInput(attrs={
                'placeholder': gettext_lazy("Enter first name"),
                'autocomplete': 'given-name',
            }),
            'last_name': forms.TextInput(attrs={
                'placeholder': gettext_lazy("Enter last name"),
                'autocomplete': 'family-name',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Keep Django's password fields, help text, validators and strip=False.
        self.fields['password1'].label = gettext_lazy("Password")
        self.fields['password1'].widget.attrs.update({
            'placeholder': gettext_lazy("Enter password"),
            'autocomplete': 'new-password',
        })
        self.fields['password2'].label = gettext_lazy("Confirm password")
        self.fields['password2'].widget.attrs.update({
            'placeholder': gettext_lazy("Confirm password"),
            'autocomplete': 'new-password',
        })

    def clean_email(self):
        email = self.cleaned_data['email']
        if UserModel.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                gettext_lazy("An account with this email already exists."),
                code='duplicate_email',
            )
        return email


class AccountLoginForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        'invalid_login': gettext_lazy("Invalid username or password."),
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Retain Django's AuthenticationForm validation and authenticate().
        self.fields['username'].label = gettext_lazy("Username")
        self.fields['username'].widget.attrs.update({
            'placeholder': gettext_lazy("Enter username"),
            'autocomplete': 'username',
        })
        self.fields['password'].label = gettext_lazy("Password")
        self.fields['password'].widget.attrs.update({
            'placeholder': gettext_lazy("Enter password"),
            'autocomplete': 'current-password',
        })


class AddressForm(forms.ModelForm):
    class Meta:
        model = Address
        fields = (
            'country', 'town', 'address', 'phone_num',
            'courier_company', 'courier_office', 'is_default',
        )
