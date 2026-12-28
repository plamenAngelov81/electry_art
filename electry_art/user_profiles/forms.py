import logging

from django.contrib.auth import get_user_model
from django.contrib.auth.forms import (
    AuthenticationForm, PasswordChangeForm, PasswordResetForm, SetPasswordForm, UserCreationForm, UsernameField,)
from django.contrib.auth.hashers import check_password
from django import forms
from django.core.mail import EmailMessage
from django.db import transaction
from django.template.loader import render_to_string
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_variables
from electry_art.user_profiles.models import Address

UserModel = get_user_model()
logger = logging.getLogger("electryart.user_profiles")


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


    @sensitive_variables()
    def clean(self):
        username = self.cleaned_data.get('username')
        with transaction.atomic():
            if username is not None and self.cleaned_data.get('password'):
                # Django may upgrade an older password hash during authenticate().
                # Serialize that write with account closure, using the normalized
                # username that AuthenticationForm passes to the default backend.
                UserModel.objects.select_for_update().filter(username=username).only('pk').first()
            return super().clean()


class AccountActionForm(forms.Form):
    password = forms.CharField(
        label=gettext_lazy("Current password"),
        strip=False,
        widget=forms.PasswordInput(attrs={
            'placeholder': gettext_lazy("Enter current password"),
            'autocomplete': 'current-password',
        }),
        error_messages={'required': gettext_lazy("Enter your current password.")},
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_password(self):
        password = self.cleaned_data['password']
        # Verification must not silently upgrade/write a password hash.
        if not check_password(password, self.user.password):
            raise forms.ValidationError(
                gettext_lazy("Incorrect password."), code='incorrect_password',
            )
        return password


    def clean_confirm(self):
        # CheckboxInput normally treats arbitrary nonempty strings as checked.
        # Require an affirmative value from the submitted form.
        if self.data.get(self.add_prefix('confirm')) not in ('on', 'true', 'True', '1', True):
            raise forms.ValidationError(
                gettext_lazy("Please confirm this action."), code='required',
            )
        return self.cleaned_data['confirm']


class AccountDeactivateForm(AccountActionForm):
    confirm = forms.BooleanField(
        label=gettext_lazy("I understand that I will need an administrator to reactivate my account."),
        error_messages={'required': gettext_lazy("Please confirm this action.")},
    )


class AccountDeleteForm(AccountActionForm):
    confirm = forms.BooleanField(
        label=gettext_lazy("I understand that this action cannot be undone."),
        error_messages={'required': gettext_lazy("Please confirm this action.")},
    )


class AccountEditForm(forms.ModelForm):
    current_password = forms.CharField(
        label=gettext_lazy("Current password"),
        required=False,
        strip=False,
        help_text=gettext_lazy("Required only when changing your email address."),
        widget=forms.PasswordInput(attrs={
            'placeholder': gettext_lazy("Enter current password"),
            'autocomplete': 'current-password',
        }),
    )

    class Meta:
        model = UserModel
        # The username and all authentication/permission fields are immutable here.
        fields = ['email', 'first_name', 'last_name']
        labels = {
            'email': gettext_lazy("Email"),
            'first_name': gettext_lazy("First name (optional)"),
            'last_name': gettext_lazy("Last name (optional)"),
        }
        widgets = {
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

    def clean_email(self):
        email = self.cleaned_data['email']
        if email != self.initial.get('email') and UserModel.objects.filter(
            email__iexact=email,
        ).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(
                gettext_lazy("An account with this email already exists."),
                code='duplicate_email',
            )
        return email

    def clean_current_password(self):
        password = self.cleaned_data['current_password']
        email = self.cleaned_data.get('email')
        if email is not None and email != self.initial.get('email'):
            if not password:
                raise forms.ValidationError(
                    gettext_lazy("Enter your current password to change your email address."),
                    code='password_required',
                )
            # Verify without rewriting the account's password hash.
            if not check_password(password, self.instance.password):
                raise forms.ValidationError(
                    gettext_lazy("Incorrect password."),
                    code='incorrect_password',
                )
        return password

    def save(self, commit=True):
        user = super().save(commit=False)
        if commit:
            # Only changed, permitted fields are written; never overwrite the
            # password hash, username, privileges or account status.
            changed_fields = [
                field for field in self._meta.fields if field in self.changed_data
            ]
            if changed_fields:
                user.save(update_fields=changed_fields)
            self.save_m2m()
        return user


def _configure_new_password_fields(fields):
    """Keep Django's help text, validators, widgets and whitespace handling."""
    fields['new_password1'].label = gettext_lazy("New password")
    fields['new_password1'].widget.attrs.update({
        'placeholder': gettext_lazy("Enter new password"),
        'autocomplete': 'new-password',
    })
    fields['new_password2'].label = gettext_lazy("Confirm new password")
    fields['new_password2'].widget.attrs.update({
        'placeholder': gettext_lazy("Confirm new password"),
        'autocomplete': 'new-password',
    })


class AccountPasswordChangeForm(PasswordChangeForm):
    error_messages = {
        **PasswordChangeForm.error_messages,
        'password_incorrect': gettext_lazy("Incorrect password."),
        'password_mismatch': gettext_lazy("The two passwords do not match."),
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['old_password'].label = gettext_lazy("Current password")
        self.fields['old_password'].widget.attrs.update({
            'placeholder': gettext_lazy("Enter current password"),
            'autocomplete': 'current-password',
        })
        _configure_new_password_fields(self.fields)


class AccountSetPasswordForm(SetPasswordForm):
    error_messages = {
        **SetPasswordForm.error_messages,
        'password_mismatch': gettext_lazy("The two passwords do not match."),
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _configure_new_password_fields(self.fields)


class AccountPasswordResetForm(PasswordResetForm):
    """Use Django's reset tokens and send plain text via the configured backend."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['email'].label = gettext_lazy("Email")
        self.fields['email'].widget.attrs.update({
            'placeholder': gettext_lazy("Enter email"),
            'autocomplete': 'email',
        })
        self.sent_count = 0
        self.failed_count = 0

    def get_users(self, email):
        # The parent also enforces active status and usable passwords.
        return (user for user in super().get_users(email) if user.deleted_at is None)

    def send_mail(
        self, subject_template_name, email_template_name, context,
        from_email, to_email, html_email_template_name=None,
    ):
        # Count actual backend results; the standard method catches send errors
        # and returns no delivery result. Never record the link or SMTP payload.
        try:
            subject = "".join(render_to_string(subject_template_name, context).splitlines())
            body = render_to_string(email_template_name, context)
            message = EmailMessage(subject=subject, body=body, from_email=from_email, to=[to_email])
            sent = message.send(fail_silently=False)
        except Exception as error:
            self.failed_count += 1
            logger.warning(
                "Password reset email failed. user_id=%s exception_type=%s",
                context['user'].pk, type(error).__name__,
            )
        else:
            if sent == 1:
                self.sent_count += 1
            else:
                self.failed_count += 1
                logger.warning(
                    "Password reset email was not accepted by the backend. user_id=%s",
                    context['user'].pk,
                )


class AddressForm(forms.ModelForm):
    class Meta:
        model = Address
        fields = (
            'country', 'town', 'address', 'phone_num',
            'courier_company', 'courier_office', 'is_default',
        )
        labels = {
            'country': gettext_lazy("Country"),
            'town': gettext_lazy("Town / City"),
            'address': gettext_lazy("Street address (optional)"),
            'phone_num': gettext_lazy("Phone"),
            'courier_company': gettext_lazy("Courier company (optional)"),
            'courier_office': gettext_lazy("Courier office (optional)"),
            'is_default': gettext_lazy("Set as default address"),
        }
        help_texts = {
            'address': gettext_lazy("For delivery to a street address, leave both courier fields empty."),
            'phone_num': gettext_lazy("Use 10–20 characters: digits, spaces and the plus sign."),
            'courier_company': gettext_lazy("For delivery to a courier office, leave the street address empty."),
            'courier_office': gettext_lazy("Enter both the courier company and the office."),
            'is_default': gettext_lazy("Your first delivery address is automatically set as the default."),
        }
        widgets = {
            'country': forms.TextInput(attrs={
                'placeholder': gettext_lazy("Enter country"),
                'autocomplete': 'country-name',
            }),
            'town': forms.TextInput(attrs={
                'placeholder': gettext_lazy("Enter town or city"),
                'autocomplete': 'address-level2',
            }),
            'address': forms.TextInput(attrs={
                'placeholder': gettext_lazy("Enter street address"),
                'autocomplete': 'street-address',
            }),
            'phone_num': forms.TextInput(attrs={
                'type': 'tel',
                'inputmode': 'tel',
                'autocomplete': 'tel',
                'placeholder': gettext_lazy("Enter phone number"),
            }),
            'courier_company': forms.TextInput(attrs={
                'placeholder': gettext_lazy("Enter courier company"),
            }),
            'courier_office': forms.TextInput(attrs={
                'placeholder': gettext_lazy("Enter courier office"),
            }),
        }
