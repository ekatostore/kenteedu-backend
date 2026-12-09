from datetime import timedelta

from django.contrib.auth import logout
from django.utils import timezone
from rest_framework import exceptions
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import BasePermission

from apps.core.methods import required_for

from .models import StaffAccount

SESSION_VERSION_KEY = "console_credentials_version"
LAST_SEEN_RESOLUTION = timedelta(minutes=5)


def staff_account_for(user) -> StaffAccount | None:
    if user is None or not user.is_authenticated:
        return None
    try:
        return user.staff_account
    except StaffAccount.DoesNotExist:
        return None


class ConsoleSessionAuthentication(SessionAuthentication):
    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        user, _ = result
        account = staff_account_for(user)
        version = request._request.session.get(SESSION_VERSION_KEY)
        if account is None or not account.can_sign_in or version != account.credentials_version:
            logout(request._request)
            raise exceptions.AuthenticationFailed(
                "Your session has ended. Please sign in again.", code="session_ended"
            )
        now = timezone.now()
        if account.last_seen_at is None or now - account.last_seen_at > LAST_SEEN_RESOLUTION:
            StaffAccount.objects.filter(pk=account.pk).update(last_seen_at=now)
            account.last_seen_at = now
        return (user, account)


class ConsolePermission(BasePermission):
    message = "You don’t have permission to do that."

    def has_permission(self, request, view) -> bool:
        account = request.auth
        if not isinstance(account, StaffAccount):
            return False
        required = required_for(view, request.method)
        if required is None:
            return True
        return account.has_permission(required)


class ConsoleViewMixin:
    authentication_classes = [ConsoleSessionAuthentication]
    permission_classes = [ConsolePermission]
    permission_required: str | dict[str, str] | None = None

    @property
    def staff(self) -> StaffAccount:
        return self.request.auth

    def initial(self, request, *args, **kwargs):
        if getattr(request._request, "school", None) is not None:
            raise exceptions.NotFound()
        super().initial(request, *args, **kwargs)
