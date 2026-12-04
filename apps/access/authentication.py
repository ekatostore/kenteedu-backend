"""Who is calling a school's API, and may they? Every school view uses SchoolViewMixin.

- SchoolSessionAuthentication: a Django session in the school's database (CSRF on unsafe
  requests) for an active account whose credentials haven't changed since sign-in.
- SchoolPermission: the view declares what it needs, per HTTP method:

      permission_required = ("students", "view")
      permission_required = {"GET": ("users", "view"), "POST": ("users", "create")}

  An optional module that's turned off answers 403 `module_off` (screen 15); anything else
  the role doesn't allow answers 403 `permission_denied` (screen 14).
"""

from django.contrib.auth import logout
from rest_framework import exceptions
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import SAFE_METHODS, BasePermission

from apps.core.methods import required_for

from . import permissions as catalogue
from .models import SchoolAccount
from .services import sessions


class ModuleOff(exceptions.PermissionDenied):
    default_code = "module_off"


class SchoolSessionAuthentication(SessionAuthentication):
    def authenticate(self, request):
        if getattr(request._request, "school", None) is None:
            return None
        result = super().authenticate(request)  # also enforces CSRF for signed-in calls
        if result is None:
            return None
        user, _ = result
        account = SchoolAccount.objects.select_related("role").filter(user=user).first()
        version = request._request.session.get(sessions.VERSION_KEY)
        if (
            account is None
            or account.status != SchoolAccount.Status.ACTIVE
            or account.is_deleted
            or version != account.credentials_version
        ):
            logout(request._request)
            raise exceptions.AuthenticationFailed(
                "Your session has ended. Please sign in again.", code="session_ended"
            )
        if account.role.key == catalogue.SUPPORT_ROLE:
            from apps.support import services as support

            if not support.still_open(request._request):
                logout(request._request)
                raise exceptions.AuthenticationFailed(
                    "The KenteEdu support session has ended.", code="session_ended"
                )
        account.user = user
        sessions.touch(request, account)
        return (user, account)


class SchoolPermission(BasePermission):
    message = "You don’t have permission to do that. Ask your School Admin if you need it."

    def has_permission(self, request, view) -> bool:
        account = request.auth
        if not isinstance(account, SchoolAccount):
            return False
        required = required_for(view, request.method)
        if (
            account.role.key == catalogue.SUPPORT_ROLE
            and request.method not in SAFE_METHODS
            and not getattr(view, "support_safe", False)
        ):
            raise exceptions.PermissionDenied(
                "KenteEdu support can look around but not change anything.",
                code="support_view_only",
            )
        if required is None:
            return True  # anyone signed in
        module, action = required
        enabled = request._request.school.enabled_modules
        if not catalogue.module_enabled(module, enabled):
            label = catalogue.BY_KEY[module].label if module in catalogue.BY_KEY else module
            raise ModuleOff(
                f"{label} is turned off for this school. A School Admin can turn it on in "
                "Settings → Modules."
            )
        if not catalogue.allows(account.permission_map(), module, action, enabled):
            raise exceptions.PermissionDenied(self.message, code="permission_denied")
        return True


class SchoolViewMixin:
    """Session auth + an active account + the view's permission. School addresses only."""

    authentication_classes = [SchoolSessionAuthentication]
    permission_classes = [SchoolPermission]
    permission_required: tuple[str, str] | dict | None = None

    @property
    def account(self) -> SchoolAccount:
        return self.request.auth

    @property
    def school(self):
        return self.request._request.school

    def initial(self, request, *args, **kwargs):
        if getattr(request._request, "school", None) is None:
            raise exceptions.NotFound()
        from apps.campuses import services as campuses

        # The campus switcher (Multi-Campus): a cookie the school app sets. Reset in
        # finalize_response, so it never outlives this request.
        self._campus_token = campuses.choose(request.COOKIES.get(campuses.COOKIE, ""))
        super().initial(request, *args, **kwargs)

    def finalize_response(self, request, response, *args, **kwargs):
        token = getattr(self, "_campus_token", None)
        if token is not None:
            from apps.campuses import services as campuses

            campuses.reset(token)
            self._campus_token = None
        return super().finalize_response(request, response, *args, **kwargs)


class PublicSchoolView:
    """Sign-in, invitation and reset endpoints: no session needed, school addresses only."""

    authentication_classes: list = []

    @property
    def school(self):
        return self.request._request.school

    def initial(self, request, *args, **kwargs):
        if getattr(request._request, "school", None) is None:
            raise exceptions.NotFound()
        super().initial(request, *args, **kwargs)
