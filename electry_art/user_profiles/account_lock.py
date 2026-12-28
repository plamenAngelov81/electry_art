"""Serialize account-owned mutations with account deactivation and deletion."""
from django.contrib.auth import HASH_SESSION_KEY, get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils.crypto import constant_time_compare


def lock_active_session_user(request):
    """Call inside atomic(), before writing anything owned by this account."""
    user = get_user_model().objects.select_for_update().filter(pk=request.user.pk).first()
    if (
        user is None
        or not user.is_active
        or user.deleted_at is not None
        or not constant_time_compare(
            request.session.get(HASH_SESSION_KEY, ""), user.get_session_auth_hash(),
        )
    ):
        # The request may have authenticated before a concurrent account action.
        # Do not let it write even if the account has since been restored.
        raise PermissionDenied
    return user


class AccountWriteLockMixin:
    """Lock before constructing forms or loading writable objects, not after."""
    locked_methods = ("POST", "PUT", "PATCH", "DELETE")

    def dispatch(self, request, *args, **kwargs):
        if request.method in self.locked_methods and request.user.is_authenticated:
            with transaction.atomic():
                request.user = lock_active_session_user(request)
                return super().dispatch(request, *args, **kwargs)
        return super().dispatch(request, *args, **kwargs)
