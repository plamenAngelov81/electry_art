from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth.views import LoginView, LogoutView, PasswordChangeView, PasswordChangeDoneView, \
    PasswordResetView, PasswordResetDoneView, PasswordResetConfirmView, PasswordResetCompleteView
from django.http import HttpResponseForbidden, HttpRequest
from django.shortcuts import render, redirect, get_object_or_404
from django import forms
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.utils.decorators import method_decorator

from django.urls import reverse_lazy
from django.views import generic, View
from django.views.generic import TemplateView
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone, translation
from django.utils.translation import gettext, gettext_lazy
from electry_art.core.breadcrumbs import Breadcrumbs
from electry_art.cart.models import Cart
from electry_art.orders.models import OrderEmailOutbox, OrderEmailStatus

from electry_art.user_profiles.account_lock import AccountWriteLockMixin, lock_active_session_user
from electry_art.user_profiles.forms import (
    AccountLoginForm, CreateProfileForm, AddressForm, AccountEditForm,
    AccountPasswordChangeForm, AccountPasswordResetForm, AccountSetPasswordForm,
    AccountDeactivateForm, AccountDeleteForm,
)
from electry_art.user_profiles.models import Address, UserProfile
from electry_art.user_profiles.signals import user_registered, _client_ip, _mask_email

import logging
import uuid

audit_logger = logging.getLogger("electryart.audit")
logger = logging.getLogger("electryart.user_profiles")


UserModel = get_user_model()


class AnonymousOnlyMixin:
    @method_decorator(never_cache)
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect('index')
        return super().dispatch(request, *args, **kwargs)


class AccountLogin(AnonymousOnlyMixin, LoginView):
    template_name = 'user_profile/account_login.html'
    authentication_form = AccountLoginForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Sign In")),
        ]
        return context

    def post(self, request, *args, **kwargs):
        # AccountLoginForm locks the matching row; keep it locked through login
        # and Django's last_login update as well.
        with transaction.atomic():
            return super().post(request, *args, **kwargs)


class AccountRegisterView(AnonymousOnlyMixin, generic.CreateView):
    template_name = 'user_profile/account_create.html'
    form_class = CreateProfileForm
    success_url = reverse_lazy('index')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Register")),
        ]
        return context

    def form_valid(self, form):
        language = getattr(self.request, "LANGUAGE_CODE", None) or translation.get_language()
        result = super().form_valid(form)

        transaction.on_commit(
            lambda: (
                logger.info("User registered. user_id=%s", self.object.pk),
                audit_logger.info("REGISTER user_id=%s", self.object.pk),
                user_registered.send(
                    sender=AccountRegisterView, user=self.object, language=language
                ),
            )
        )

        login(self.request, self.object)
        return result


class AccountLogOut(LogoutView):
    next_page = reverse_lazy('index')


@method_decorator(never_cache, name='dispatch')
class AccountDetailsView(LoginRequiredMixin, generic.DetailView):
    template_name = 'user_profile/account_details.html'
    model = UserModel

    def get_object(self, queryset=None):
        return self.request.user

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['breadcrumbs'] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Profile Details")),
        ]
        return context


@method_decorator(never_cache, name='dispatch')
class AccountEditView(LoginRequiredMixin, AccountWriteLockMixin, generic.UpdateView):
    model = UserModel
    template_name = 'user_profile/account_edit.html'
    form_class = AccountEditForm

    def get_object(self, queryset=None):
        return self.request.user

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['breadcrumbs'] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Profile Details"), reverse_lazy('account_details')),
            Breadcrumbs.item(gettext_lazy("Edit Profile")),
        ]
        return context

    def form_valid(self, form):
        response = super().form_valid(form)

        ip = _client_ip(self.request)
        actor_id = getattr(self.request.user, "pk", None)
        target_id = getattr(self.object, "pk", None)

        transaction.on_commit(lambda: (
            logger.info("Profile updated. actor_id=%s target_user_id=%s ip=%s", actor_id, target_id, ip),
            audit_logger.info("PROFILE_UPDATED actor_id=%s target_user_id=%s ip=%s", actor_id, target_id, ip),
        ))
        messages.success(self.request, gettext("Your profile has been updated successfully."))

        return response

    def get_success_url(self):
        return reverse_lazy('account_details')


@method_decorator(never_cache, name='dispatch')
@method_decorator(sensitive_post_parameters('password'), name='dispatch')
class AccountActionView(LoginRequiredMixin, View):
    success_url = reverse_lazy("index")

    def forbidden(self, user):
        return user.is_staff or user.is_superuser

    def render_form(self, request, form):
        return render(request, self.template_name, {
            'form': form,
            'breadcrumbs': [
                Breadcrumbs.home(),
                Breadcrumbs.item(gettext_lazy("Profile Details"), reverse_lazy('account_details')),
                Breadcrumbs.item(self.breadcrumb_title),
            ],
        })

    def get(self, request):
        if self.forbidden(request.user):
            return HttpResponseForbidden(gettext("Privileged accounts cannot perform this action here."))
        return self.render_form(request, self.form_class(user=request.user))

    def post(self, request):
        with transaction.atomic():
            user = lock_active_session_user(request)
            if self.forbidden(user):
                return HttpResponseForbidden(gettext("Privileged accounts cannot perform this action here."))
            form = self.form_class(request.POST, user=user)
            if not form.is_valid():
                return self.render_form(request, form)

            self.apply_action(user, form)
            actor_id, ip = user.pk, _client_ip(request)
            event = self.audit_event
            transaction.on_commit(lambda: (
                logger.info("%s actor_id=%s target_user_id=%s ip=%s", event, actor_id, actor_id, ip),
                audit_logger.info("%s actor_id=%s target_user_id=%s ip=%s", event, actor_id, actor_id, ip),
            ))

        logout(request)
        messages.success(request, self.success_message)
        return redirect(self.success_url)


class AccountDeactivateView(AccountActionView):
    template_name = "user_profile/account_deactivate.html"
    form_class = AccountDeactivateForm
    breadcrumb_title = gettext_lazy("Deactivate account")
    success_message = gettext_lazy("Your account has been deactivated successfully.")
    audit_event = "ACCOUNT_DEACTIVATED"

    def apply_action(self, user, form):
        # A fresh salt invalidates all existing authentication session hashes
        # and password reset tokens without changing the customer's password.
        user.set_password(form.cleaned_data['password'])
        user.is_active = False
        user.save(update_fields=['password', 'is_active'])


class AccountRecoveryAccessMixin(LoginRequiredMixin, UserPassesTestMixin):
    request: HttpRequest

    def test_func(self) -> bool:
        user = self.request.user
        return bool(user.is_active and (user.is_staff or user.is_superuser))

    def recovery_queryset(self) -> QuerySet:
        qs = UserProfile.objects.all()
        if not self.request.user.is_superuser:
            qs = qs.filter(is_staff=False, is_superuser=False)
        return qs

    def recovery_breadcrumbs(self, *, restoring=False):
        breadcrumbs = [Breadcrumbs.home()]
        if self.request.user.is_superuser:
            breadcrumbs.append(
                Breadcrumbs.item(gettext_lazy("SuperUser Panel"), reverse_lazy('superuser_panel'))
            )
        if restoring:
            breadcrumbs.extend([
                Breadcrumbs.item(gettext_lazy("Search users by email"), reverse_lazy('user_email_search')),
                Breadcrumbs.item(gettext_lazy("Restore account")),
            ])
        else:
            breadcrumbs.append(Breadcrumbs.item(gettext_lazy("Search users by email")))
        return breadcrumbs

    @staticmethod
    def can_restore(user: UserProfile) -> bool:
        return (
            not user.is_active
            and user.deleted_at is None
            and user.has_usable_password()
            and not user.email.lower().endswith('@deleted.invalid')
        )


class UserEmailSearchForm(forms.Form):
    email = forms.EmailField(
        max_length=254,
        label=gettext_lazy("User email"),
        widget=forms.EmailInput(attrs={
            'placeholder': gettext_lazy("Enter email"),
            'autocomplete': 'off',
        }),
    )


class AccountRestoreForm(forms.Form):
    confirm = forms.BooleanField(
        label=gettext_lazy("I confirm that I have verified the customer's identity."),
        error_messages={'required': gettext_lazy("Please confirm this action.")},
    )

    def clean_confirm(self):
        # A nonempty arbitrary string is not an explicit confirmation.
        if self.data.get(self.add_prefix('confirm')) not in ('on', 'true', 'True', '1', True):
            raise forms.ValidationError(gettext_lazy("Please confirm this action."), code='required')
        return self.cleaned_data['confirm']


@method_decorator(never_cache, name='dispatch')
@method_decorator(sensitive_post_parameters('email'), name='dispatch')
class UserEmailSearchView(AccountRecoveryAccessMixin, View):
    template_name = 'user_profile/user_search_results.html'

    def render_search(self, request, form, *, results=None, searched=False):
        return render(request, self.template_name, {
            'form': form,
            'results': results if results is not None else [],
            'searched': searched,
            'breadcrumbs': self.recovery_breadcrumbs(),
        })

    def get(self, request):
        return self.render_search(request, UserEmailSearchForm())

    def post(self, request):
        form = UserEmailSearchForm(request.POST)
        results = []
        searched = form.is_valid()
        if searched:
            # Keep deleted/anonymized accounts out of search, even if someone
            # knows their replacement email. The restore guard below is separate.
            users = self.recovery_queryset().filter(
                email__iexact=form.cleaned_data['email'],
                deleted_at__isnull=True,
            ).exclude(email__iendswith='@deleted.invalid').order_by('pk')
            for user in users:
                results.append({'account': user, 'can_restore': self.can_restore(user)})
                audit_logger.info(
                    'USER_SEARCH_MATCH actor_id=%s target_user_id=%s ip=%s',
                    request.user.pk, user.pk, _client_ip(request),
                )
        return self.render_search(request, form, results=results, searched=searched)


class AccountRestorePageMixin(AccountRecoveryAccessMixin):
    template_name = 'user_profile/account_restore.html'
    receipt_session_key = 'account_restore_receipt'

    def render_restore(self, request, account, form=None, *, restored=False):
        return render(request, self.template_name, {
            'account': account,
            'form': form,
            'restored': restored,
            'breadcrumbs': self.recovery_breadcrumbs(restoring=True),
        })


@method_decorator(never_cache, name='dispatch')
class AccountRestoreView(AccountRestorePageMixin, View):
    def get(self, request, pk):
        account = get_object_or_404(self.recovery_queryset(), pk=pk)
        if not self.can_restore(account):
            return HttpResponseForbidden(gettext("Account cannot be restored."))
        return self.render_restore(request, account, AccountRestoreForm())

    def post(self, request, pk):
        with transaction.atomic():
            account = get_object_or_404(self.recovery_queryset().select_for_update(), pk=pk)
            if not self.can_restore(account):
                return HttpResponseForbidden(gettext("Account cannot be restored."))
            form = AccountRestoreForm(request.POST)
            if not form.is_valid():
                return self.render_restore(request, account, form)
            account.is_active = True
            account.save(update_fields=['is_active'])
            actor_id, target_id, ip = request.user.pk, account.pk, _client_ip(request)
            transaction.on_commit(lambda: audit_logger.info(
                'ACCOUNT_RESTORED actor_id=%s target_user_id=%s ip=%s', actor_id, target_id, ip))
        # POST-Redirect-GET: the success page must survive reload and language
        # switching without submitting the restoration a second time.
        # Keep only the latest successful restoration for this admin session.
        request.session[self.receipt_session_key] = {
            'actor_id': actor_id,
            'target_id': target_id,
        }
        return redirect('account_restore_complete', pk=target_id)


@method_decorator(never_cache, name='dispatch')
class AccountRestoreCompleteView(AccountRestorePageMixin, View):
    http_method_names = ['get', 'head', 'options']

    def get(self, request, pk):
        # A URL alone is not proof of a successful restoration by this session.
        if request.session.get(self.receipt_session_key) != {
            'actor_id': request.user.pk,
            'target_id': pk,
        }:
            return redirect('user_email_search')

        account = self.recovery_queryset().filter(
            pk=pk, is_active=True, deleted_at__isnull=True,
        ).exclude(email__iendswith='@deleted.invalid').first()
        if account is None or not account.has_usable_password():
            return redirect('user_email_search')

        return self.render_restore(request, account, restored=True)


class AccountDeleteView(AccountActionView):
    template_name = "user_profile/account_delete.html"
    form_class = AccountDeleteForm
    breadcrumb_title = gettext_lazy("Permanently delete account")
    success_message = gettext_lazy("Your account has been permanently deleted successfully.")
    audit_event = "ACCOUNT_DELETED"

    def apply_action(self, user, form):
        # Random suffix avoids collisions with ordinary registered usernames.
        while True:
            token = uuid.uuid4().hex[:24]
            username = f'deleted_{token}'
            email = f'{username}@deleted.invalid'
            if not UserProfile.objects.filter(username__iexact=username).exists() and not UserProfile.objects.filter(email__iexact=email).exists():
                break
        user.username = username
        user.email = email
        user.first_name = None
        user.last_name = None
        user.is_active = False
        user.is_staff = False
        user.is_superuser = False
        user.deleted_at = timezone.now()
        user.set_unusable_password()
        user.save(update_fields=['username', 'email', 'first_name', 'last_name', 'is_active', 'is_staff', 'is_superuser', 'deleted_at', 'password'])
        user.groups.clear()
        user.user_permissions.clear()
        Address.objects.filter(user=user).delete()
        Cart.objects.filter(user=user).delete()
        user.likes.all().delete()


@method_decorator(never_cache, name='dispatch')
class ChangeAccPasswordView(LoginRequiredMixin, AccountWriteLockMixin, PasswordChangeView):
    form_class = AccountPasswordChangeForm
    template_name = "user_passwords/change_password.html"
    success_url = reverse_lazy("password_change_done")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['breadcrumbs'] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Profile Details"), reverse_lazy('account_details')),
            Breadcrumbs.item(gettext_lazy("Change Password")),
        ]
        return context

    def form_valid(self, form):
        response = super().form_valid(form)

        ip = _client_ip(self.request)
        user_id = getattr(self.request.user, "pk", None)

        transaction.on_commit(lambda: (
            logger.info("Password changed. user_id=%s ip=%s", user_id, ip),
            audit_logger.info("PASSWORD_CHANGED user_id=%s ip=%s", user_id, ip),
        ))

        return response


@method_decorator(never_cache, name='dispatch')
class PassChanged(PasswordChangeDoneView):
    template_name = "user_passwords/change_pass_successful.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['breadcrumbs'] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Profile Details"), reverse_lazy('account_details')),
            Breadcrumbs.item(gettext_lazy("Change Password"), reverse_lazy('change_password')),
            Breadcrumbs.item(gettext_lazy("Password change successful")),
        ]
        return context


@method_decorator(never_cache, name='dispatch')
class PasswordReset(PasswordResetView):
    form_class = AccountPasswordResetForm
    template_name = "user_passwords/password_reset.html"
    success_url = reverse_lazy("password_reset_done")
    subject_template_name = "user_passwords/password_reset_subject.txt"
    email_template_name = "user_passwords/password_reset_email.txt"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['breadcrumbs'] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Password Reset")),
        ]
        return context

    def form_valid(self, form):
        email_mask = _mask_email(form.cleaned_data.get("email"))
        ip = _client_ip(self.request)

        logger.info("Password reset requested. email=%s ip=%s", email_mask, ip)
        audit_logger.info("PASSWORD_RESET_REQUESTED email=%s ip=%s", email_mask, ip)

        # The configured, validated origin is authoritative, not the Host header.
        processing_failed = False
        try:
            origin = urlsplit(settings.SITE_BASE_URL)
            form.save(
                domain_override=origin.netloc,
                use_https=origin.scheme == "https",
                request=self.request,
                token_generator=self.token_generator,
                from_email=self.from_email,
                email_template_name=self.email_template_name,
                subject_template_name=self.subject_template_name,
                extra_email_context=self.extra_email_context,
            )
        except Exception as error:
            processing_failed = True
            # Exception messages and tracebacks may contain sensitive mail data.
            logger.warning(
                "Password reset processing failed. email=%s ip=%s exception_type=%s",
                email_mask, ip, type(error).__name__,
            )
            audit_logger.info(
                "PASSWORD_RESET_EMAIL_FAILED email=%s ip=%s reason=processing_error",
                email_mask, ip,
            )

        if form.sent_count:
            logger.info("Password reset email accepted. email=%s count=%s ip=%s", email_mask, form.sent_count, ip)
            audit_logger.info("PASSWORD_RESET_EMAIL_SENT email=%s count=%s ip=%s", email_mask, form.sent_count, ip)

        if form.failed_count:
            audit_logger.info("PASSWORD_RESET_EMAIL_FAILED email=%s count=%s ip=%s", email_mask, form.failed_count, ip)

        if not processing_failed and not form.sent_count and not form.failed_count:
            audit_logger.info("PASSWORD_RESET_EMAIL_SKIPPED email=%s ip=%s reason=no_eligible_account", email_mask, ip)

        # Keep the same public response for unknown, inactive or unusable
        # accounts, and for backend failure.
        return redirect(self.get_success_url())


@method_decorator(never_cache, name='dispatch')
class PasswordResetDone(PasswordResetDoneView):
    template_name = "user_passwords/password_reset_done.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['breadcrumbs'] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Password Reset"), reverse_lazy('reset_password')),
            Breadcrumbs.item(gettext_lazy("Password reset request received")),
        ]
        return context


class PasswordResetConfirm(PasswordResetConfirmView):
    form_class = AccountSetPasswordForm
    template_name = "user_passwords/password_reset_confirm.html"
    success_url = reverse_lazy("password_reset_complete")
    post_reset_login = False

    def dispatch(self, request, *args, **kwargs):
        if request.method in ('POST', 'PUT'):
            # Hold the row through Django's token validation and password save.
            with transaction.atomic():
                return super().dispatch(request, *args, **kwargs)
        return super().dispatch(request, *args, **kwargs)

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        if user is not None and self.request.method in ('POST', 'PUT'):
            user = UserModel.objects.select_for_update().filter(pk=user.pk).first()
        # An account may have been deactivated after the link was generated.
        if user is None or not user.is_active or user.deleted_at is not None or not user.has_usable_password():
            return None
        return user

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        title = gettext_lazy("Enter new password") if self.validlink else gettext_lazy("Invalid or expired link")
        context['breadcrumbs'] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Password Reset"), reverse_lazy('reset_password')),
            Breadcrumbs.item(title),
        ]
        return context

    def form_valid(self, form):
        response = super().form_valid(form)

        ip = _client_ip(self.request)
        user_id = getattr(form.user, "pk", None)

        transaction.on_commit(lambda: (
            logger.info("Password reset completed. user_id=%s ip=%s", user_id, ip),
            audit_logger.info("PASSWORD_RESET_COMPLETED user_id=%s ip=%s", user_id, ip),
        ))

        # A reset requires a fresh sign-in even if this browser already had
        # an authenticated session for a different account.
        if self.request.user.is_authenticated:
            logout(self.request)

        return response


@method_decorator(never_cache, name='dispatch')
class PasswordResetComplete(PasswordResetCompleteView):
    template_name = "user_passwords/password_reset_complete.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['breadcrumbs'] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Password Reset"), reverse_lazy('reset_password')),
            Breadcrumbs.item(gettext_lazy("Your password was reset")),
        ]
        return context


@method_decorator(never_cache, name='dispatch')
class SuperuserPanelView(LoginRequiredMixin, UserPassesTestMixin, TemplateView):
    template_name = 'user_profile/superuser_panel.html'

    def test_func(self):
        return self.request.user.is_active and self.request.user.is_superuser

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("SuperUser Panel")),
        ]
        context["failed_email_count"] = OrderEmailOutbox.objects.filter(
            status=OrderEmailStatus.FAILED,
            manually_sent_at__isnull=True,
        ).count()
        return context


def _log_address_event(request, event, address_id):
    user_id = request.user.pk
    ip = _client_ip(request)
    transaction.on_commit(
        lambda: audit_logger.info(
            "%s user_id=%s address_id=%s ip=%s", event, user_id, address_id, ip
        )
    )


class AddressBreadcrumbMixin:
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['breadcrumbs'] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Profile Details"), reverse_lazy('account_details')),
            Breadcrumbs.item(self.breadcrumb_title),
        ]
        context['cancel_url'] = reverse_lazy('account_details')
        return context


@method_decorator(never_cache, name='dispatch')
class AddressCreateView(LoginRequiredMixin, AccountWriteLockMixin, AddressBreadcrumbMixin, generic.CreateView):
    model = Address
    form_class = AddressForm
    template_name = 'user_profile/address_create.html'
    breadcrumb_title = gettext_lazy("Add Delivery Address")

    def from_checkout(self):
        # Use a fixed return target, never a user-supplied redirect URL.
        return self.request.GET.get('from') == 'checkout'

    def get_success_url(self):
        if self.from_checkout():
            return reverse_lazy('checkout')
        return reverse_lazy('account_details')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.from_checkout():
            has_addresses = self.request.user.addresses.exists()
            context['cancel_url'] = reverse_lazy('checkout' if has_addresses else 'cart_view')
            context['breadcrumbs'] = [
                Breadcrumbs.home(),
                Breadcrumbs.item(gettext_lazy("Cart"), reverse_lazy('cart_view')),
                Breadcrumbs.item(gettext_lazy("Checkout"), reverse_lazy('checkout') if has_addresses else ''),
                Breadcrumbs.item(self.breadcrumb_title),
            ]
        return context

    def form_valid(self, form):
        # The owner row is already locked by AccountWriteLockMixin.
        with transaction.atomic():
            form.instance.user = self.request.user
            existing = Address.objects.filter(user=self.request.user)
            # The first current address is always default; later ones are opt-in.
            form.instance.is_default = not existing.exists() or form.cleaned_data['is_default']
            if form.instance.is_default:
                existing.filter(is_default=True).update(is_default=False)
            response = super().form_valid(form)
            _log_address_event(self.request, "ADDRESS_CREATED", self.object.pk)

        messages.success(self.request, gettext("Delivery address added successfully."))
        return response


@method_decorator(never_cache, name='dispatch')
class AddressUpdateView(LoginRequiredMixin, AccountWriteLockMixin, AddressBreadcrumbMixin, generic.UpdateView):
    model = Address
    form_class = AddressForm
    template_name = 'user_profile/address_edit.html'
    breadcrumb_title = gettext_lazy("Edit Delivery Address")
    success_url = reverse_lazy('account_details')

    def get_queryset(self):
        return Address.objects.filter(user=self.request.user)

    def form_valid(self, form):
        with transaction.atomic():
            # The address may have been deleted after loading the form.
            current = get_object_or_404(self.get_queryset(), pk=self.object.pk)
            if form.cleaned_data['is_default']:
                Address.objects.filter(user=self.request.user, is_default=True).exclude(
                    pk=current.pk
                ).update(is_default=False)
            form.instance.user = self.request.user
            response = super().form_valid(form)
            _log_address_event(self.request, "ADDRESS_UPDATED", self.object.pk)

        messages.success(self.request, gettext("Delivery address updated successfully."))
        return response


@method_decorator(never_cache, name='dispatch')
class AddressDeleteView(LoginRequiredMixin, AccountWriteLockMixin, AddressBreadcrumbMixin, generic.DeleteView):
    model = Address
    template_name = 'user_profile/address_delete.html'
    breadcrumb_title = gettext_lazy("Delete Address")
    http_method_names = ['get', 'post', 'head', 'options']
    success_url = reverse_lazy('account_details')

    def get_queryset(self):
        return Address.objects.filter(user=self.request.user)

    def form_valid(self, form):
        with transaction.atomic():
            self.object = get_object_or_404(self.get_queryset(), pk=self.object.pk)
            address_id = self.object.pk
            response = super().form_valid(form)
            _log_address_event(self.request, "ADDRESS_DELETED", address_id)

        messages.success(self.request, gettext("Delivery address deleted successfully."))
        return response
