"""The school API: sign-in (screens 02, 09–12), My profile (10), Settings → Users (03) and
Roles & permissions (04). Only served on a school's address."""

from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.errors import ApiError, NotFoundError

from . import permissions as catalogue
from . import serializers as s
from .authentication import PublicSchoolView, SchoolViewMixin
from .models import Role, SchoolAccount
from .services import (
    invitations,
    passwords,
    reset,
    roles,
    security,
    sessions,
    signin,
    users,
)

TAGS = {
    "auth": ["School · sign-in"],
    "me": ["School · my profile"],
    "users": ["School · users"],
    "roles": ["School · roles"],
}


def _signed_in(request, school, outcome: signin.Outcome) -> Response:
    if outcome.status != "signed_in":
        return Response({"status": outcome.status, **outcome.challenge})
    response = Response(
        {
            "status": "signed_in",
            "redirect_to": "/dashboard",
            "account": s.account_summary(outcome.account, school),
            # The CSRF token changes at sign-in; this is the new one.
            "csrf_token": get_token(request._request),
        }
    )
    if outcome.trusted_cookie:
        sessions.set_trusted_cookie(response, outcome.trusted_cookie)
    return response


# --- public: sign-in ----------------------------------------------------------------------------


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]

    @extend_schema(tags=TAGS["auth"], summary="Get a CSRF token (also set as a cookie)")
    def get(self, request):
        return Response({"csrf_token": get_token(request._request)})


class SchoolBrandView(PublicSchoolView, APIView):
    """The left panel of the sign-in screens: the school's name and address."""

    permission_classes = [AllowAny]

    @extend_schema(tags=TAGS["auth"], summary="The school behind this address")
    def get(self, request):
        from apps.school.models import SchoolLogo, SchoolProfile

        school = self.school
        logo = SchoolLogo.objects.filter(pk=1).only("sha256").first()
        profile = (
            SchoolProfile.objects.filter(pk=1)
            .only("motto", "primary_colour", "accent_colour")
            .first()
        )
        return Response(
            {
                "name": school.name,
                "slug": school.slug,
                "initial": school.name[:1].upper(),
                "address": school.address,
                "read_only": school.status == "read_only",
                "logo_url": f"/api/v1/school/logo/?v={logo.sha256[:12]}" if logo else None,
                "motto": profile.motto if profile else "",
                "colours": {"primary": profile.primary_colour, "accent": profile.accent_colour}
                if profile
                else None,
            }
        )


@method_decorator(csrf_protect, name="dispatch")
class SignInView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_sign_in"

    @extend_schema(
        tags=TAGS["auth"],
        summary="Sign in with email or phone and password (screen 02)",
        request=s.SignInSerializer,
    )
    def post(self, request):
        data = s.SignInSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return _signed_in(
            request, self.school, signin.with_password(request, **data.validated_data)
        )


@method_decorator(csrf_protect, name="dispatch")
class TwoStepVerifyView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_sign_in"

    @extend_schema(
        tags=TAGS["auth"],
        summary="Enter the two-step code (screen 12)",
        request=s.TwoStepSerializer,
    )
    def post(self, request):
        data = s.TwoStepSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return _signed_in(
            request, self.school, signin.verify_two_step(request, **data.validated_data)
        )


@method_decorator(csrf_protect, name="dispatch")
class TwoStepResendView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_code"

    @extend_schema(tags=TAGS["auth"], summary="Text the two-step code again", request=None)
    def post(self, request):
        return Response(signin.resend_two_step(request).as_dict())


@method_decorator(csrf_protect, name="dispatch")
class CodeRequestView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_code"

    @extend_schema(
        tags=TAGS["auth"],
        summary="Text a one-time sign-in code (same answer for every number)",
        request=s.CodeRequestSerializer,
    )
    def post(self, request):
        data = s.CodeRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        sent = signin.request_code(request, phone=data.validated_data["phone"])
        return Response(sent.as_dict(), status=status.HTTP_202_ACCEPTED)


@method_decorator(csrf_protect, name="dispatch")
class CodeVerifyView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_sign_in"

    @extend_schema(
        tags=TAGS["auth"], summary="Sign in with the SMS code", request=s.CodeVerifySerializer
    )
    def post(self, request):
        data = s.CodeVerifySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return _signed_in(request, self.school, signin.verify_code(request, **data.validated_data))


@method_decorator(csrf_protect, name="dispatch")
class SignOutView(PublicSchoolView, APIView):
    """Always succeeds, even if the session has already ended."""

    permission_classes = [AllowAny]

    @extend_schema(tags=TAGS["auth"], summary="Sign out", request=None, responses={204: None})
    def post(self, request):
        sessions.sign_out(request)
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- public: invitations (screen 09) -------------------------------------------------------------


@method_decorator(csrf_protect, name="dispatch")
class InvitationInspectView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_links"

    @extend_schema(tags=TAGS["auth"], summary="Open an invitation link", request=s.TokenSerializer)
    def post(self, request):
        data = s.TokenSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        invitation = invitations.find(data.validated_data["token"])
        return Response(invitations.summary(self.school, invitation))


@method_decorator(csrf_protect, name="dispatch")
class InvitationAcceptView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_links"

    @extend_schema(
        tags=TAGS["auth"],
        summary="Set a password, join the school and sign in",
        request=s.AcceptInvitationSerializer,
    )
    def post(self, request):
        data = s.AcceptInvitationSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        account = invitations.accept(request, self.school, **data.validated_data)
        body = _signed_in(request, self.school, signin.Outcome("signed_in", account=account)).data
        # School Admins go on to the setup wizard (Phase 5); everyone else to the dashboard.
        if account.role.key in catalogue.ADMIN_ROLE_KEYS:
            body["redirect_to"] = "/setup"
        return Response(body, status=status.HTTP_201_CREATED)


# --- public: password reset (screens 10 and 11) -----------------------------------------------


@method_decorator(csrf_protect, name="dispatch")
class ResetRequestView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_code"

    @extend_schema(
        tags=TAGS["auth"],
        summary="Send reset instructions (same answer whether or not the account exists)",
        request=s.ResetRequestSerializer,
    )
    def post(self, request):
        data = s.ResetRequestSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        body = reset.request_reset(request, self.school, **data.validated_data)
        return Response(body, status=status.HTTP_202_ACCEPTED)


@method_decorator(csrf_protect, name="dispatch")
class ResetVerifyCodeView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_sign_in"

    @extend_schema(
        tags=TAGS["auth"],
        summary="Swap the SMS reset code for a reset token",
        request=s.CodeVerifySerializer,
    )
    def post(self, request):
        data = s.CodeVerifySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        token = reset.verify_code(
            phone=data.validated_data["phone"], code=data.validated_data["code"]
        )
        return Response({"token": token})


@method_decorator(csrf_protect, name="dispatch")
class ResetInspectView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_links"

    @extend_schema(tags=TAGS["auth"], summary="Open a reset link", request=s.TokenSerializer)
    def post(self, request):
        data = s.TokenSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return Response(reset.inspect(data.validated_data["token"]))


@method_decorator(csrf_protect, name="dispatch")
class ResetCheckView(PublicSchoolView, APIView):
    """The live checklist on screen 11, including "Not used before"."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_links"

    @extend_schema(
        tags=TAGS["auth"], summary="Check a new password", request=s.PasswordCheckSerializer
    )
    def post(self, request):
        data = s.PasswordCheckSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        _, account = reset.find_link(data.validated_data.get("token", ""))
        return Response(passwords.evaluate(data.validated_data["password"], account.user))


@method_decorator(csrf_protect, name="dispatch")
class ResetCompleteView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_links"

    @extend_schema(
        tags=TAGS["auth"], summary="Save the new password", request=s.ResetCompleteSerializer
    )
    def post(self, request):
        data = s.ResetCompleteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        reset.complete(
            request,
            self.school,
            token=values["token"],
            password=values["new_password"],
            confirm_password=values["confirm_password"],
            sign_out_other_devices=values["sign_out_other_devices"],
        )
        return Response({"status": "password_changed", "redirect_to": "/sign-in"})


# --- my profile & security (screen 10) -------------------------------------------------------


class MeView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAGS["me"], summary="The signed-in person, their role and permissions")
    def get(self, request):
        return Response(s.account_summary(self.account, self.school, request))


class ProfileView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAGS["me"], summary="Edit my profile", request=s.ProfileSerializer)
    def patch(self, request):
        data = s.ProfileSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        security.update_profile(request, self.account, data.validated_data)
        account = SchoolAccount.objects.select_related("user", "role").get(pk=self.account.pk)
        return Response(s.account_summary(account, self.school))


class ChangePasswordView(SchoolViewMixin, APIView):
    @extend_schema(
        tags=TAGS["me"],
        summary="Change my password (signs out my other devices)",
        request=s.ChangePasswordSerializer,
        responses={204: None},
    )
    def post(self, request):
        data = s.ChangePasswordSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        security.change_password(
            request,
            self.account,
            current_password=values["current_password"],
            new_password=values["new_password"],
            confirm=values["confirm_password"],
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class PasswordCheckView(SchoolViewMixin, APIView):
    @extend_schema(
        tags=TAGS["me"], summary="Check a new password", request=s.PasswordCheckSerializer
    )
    def post(self, request):
        data = s.PasswordCheckSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return Response(passwords.evaluate(data.validated_data["password"], self.account.user))


class TwoStepView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAGS["me"], summary="My two-step verification")
    def get(self, request):
        return Response(security.two_step_state(self.account))


class TwoStepSmsStartView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAGS["me"], summary="Text a code to turn on SMS two-step", request=None)
    def post(self, request):
        return Response(security.start_sms(request, self.account).as_dict())


class TwoStepSmsConfirmView(SchoolViewMixin, APIView):
    @extend_schema(
        tags=TAGS["me"], summary="Confirm the code: SMS two-step is on", request=s.CodeSerializer
    )
    def post(self, request):
        data = s.CodeSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        account = security.confirm_sms(request, self.account, code=data.validated_data["code"])
        return Response(security.two_step_state(account))


class AuthenticatorStartView(SchoolViewMixin, APIView):
    @extend_schema(
        tags=TAGS["me"], summary="Set up an authenticator app: the code to scan", request=None
    )
    def post(self, request):
        return Response(security.start_authenticator(request, self.account))


class AuthenticatorConfirmView(SchoolViewMixin, APIView):
    @extend_schema(
        tags=TAGS["me"], summary="Confirm the first code from the app", request=s.CodeSerializer
    )
    def post(self, request):
        data = s.CodeSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        account = security.confirm_authenticator(
            request, self.account, code=data.validated_data["code"]
        )
        return Response(security.two_step_state(account))


class TwoStepDisableView(SchoolViewMixin, APIView):
    @extend_schema(
        tags=TAGS["me"],
        summary="Turn two-step off (if not required)",
        request=s.CurrentPasswordSerializer,
    )
    def post(self, request):
        data = s.CurrentPasswordSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        account = security.disable(
            request, self.account, current_password=data.validated_data["current_password"]
        )
        return Response(security.two_step_state(account))


class DeviceListView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAGS["me"], summary="Signed-in devices")
    def get(self, request):
        devices = sessions.active_devices(self.account.user)
        current = sessions.current_device_id(request)
        devices.sort(key=lambda d: (d.pk != current, -d.last_seen_at.timestamp()))
        return Response(
            s.DeviceSerializer(devices, many=True, context={"current_device": current}).data
        )


class DeviceDetailView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAGS["me"], summary="Sign out one device", responses={204: None})
    def delete(self, request, device_id: int):
        device = self.account.user.device_sessions.filter(pk=device_id).first()
        if device is None:
            raise NotFoundError("That device isn’t signed in.")
        if device.pk == sessions.current_device_id(request):
            raise ApiError("To sign out this device, use Sign out.", code="current_device")
        sessions.end_device(device)
        return Response(status=status.HTTP_204_NO_CONTENT)


class SignOutOthersView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAGS["me"], summary="Sign out of all other devices", request=None)
    def post(self, request):
        count = sessions.end_other_devices(
            self.account.user, keep_session_key=request._request.session.session_key
        )
        return Response({"signed_out": count})


# --- Settings → Users (screen 03) --------------------------------------------------------------


def _target(account_id) -> SchoolAccount:
    account = users.accounts().filter(public_id=account_id).first()
    if account is None:
        raise NotFoundError("That person doesn’t have an account here.")
    return account


class UserListView(SchoolViewMixin, ListAPIView):
    permission_required = ("users", "view")
    serializer_class = s.UserRowSerializer

    def get_queryset(self):
        return users.search(self.request.query_params)

    @extend_schema(
        tags=TAGS["users"],
        summary="Users (screen 03)",
        parameters=[
            OpenApiParameter("q"),
            OpenApiParameter("role"),
            OpenApiParameter("status", enum=list(SchoolAccount.Status.values)),
            OpenApiParameter("two_step", enum=["on", "off"]),
        ],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class UserStatsView(SchoolViewMixin, APIView):
    permission_required = ("users", "view")

    @extend_schema(tags=TAGS["users"], summary="The four figures on screen 03")
    def get(self, request):
        return Response(users.stats())


class InviteView(SchoolViewMixin, APIView):
    permission_required = ("users", "create")
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_invitations"

    @extend_schema(
        tags=TAGS["users"],
        summary="Invite one person",
        request=s.InviteSerializer,
        responses={201: s.UserRowSerializer},
    )
    def post(self, request):
        data = s.InviteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        account = invitations.invite(
            self.school,
            invitations.Invitee(
                full_name=values["full_name"],
                identifier=values["identifier"],
                role=values["role"],
                phone=values.get("phone", ""),
            ),
            by=request.user,
            send_email=values["send_email"],
            send_sms=values["send_sms"],
            require_two_step=values["require_two_step"],
            request=request._request,
        )
        account = users.accounts().get(pk=account.pk)
        return Response(s.UserRowSerializer(account).data, status=status.HTTP_201_CREATED)


class BulkInviteView(SchoolViewMixin, APIView):
    """ "Several (paste a list)": each row is invited separately; bad rows are reported."""

    permission_required = ("users", "create")
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_invitations"

    @extend_schema(
        tags=TAGS["users"], summary="Invite several people", request=s.BulkInviteSerializer
    )
    def post(self, request):
        data = s.BulkInviteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        roles_by_key = {r.key: r for r in Role.objects.all()}
        roles_by_name = {r.name.lower(): r for r in roles_by_key.values()}
        results = []
        for number, row in enumerate(values["rows"], start=1):
            wanted = (row.get("role") or "").strip()
            role = roles_by_key.get(wanted) or roles_by_name.get(wanted.lower()) or values["role"]
            try:
                account = invitations.invite(
                    self.school,
                    invitations.Invitee(row["full_name"], row["identifier"], role),
                    by=request.user,
                    send_email=values["send_email"],
                    send_sms=values["send_sms"],
                    require_two_step=values["require_two_step"],
                    request=request._request,
                )
                results.append({"row": number, "ok": True, "id": str(account.public_id)})
            except ApiError as error:
                results.append({"row": number, "ok": False, "error": str(error.detail)})
        invited = sum(1 for r in results if r["ok"])
        return Response(
            {"invited": invited, "failed": len(results) - invited, "results": results},
            status=status.HTTP_201_CREATED if invited else status.HTTP_200_OK,
        )


class UserDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("users", "view"), "PATCH": ("users", "edit")}

    @extend_schema(tags=TAGS["users"], summary="One user", responses=s.UserRowSerializer)
    def get(self, request, account_id):
        return Response(s.UserRowSerializer(_target(account_id)).data)

    @extend_schema(
        tags=TAGS["users"],
        summary="Change someone's role",
        request=s.UserUpdateSerializer,
        responses=s.UserRowSerializer,
    )
    def patch(self, request, account_id):
        target = _target(account_id)
        data = s.UserUpdateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        users.change_role(
            target, data.validated_data["role"], by=self.account, request=request._request
        )
        return Response(s.UserRowSerializer(_target(account_id)).data)


class _UserAction(SchoolViewMixin, APIView):
    permission_required = ("users", "edit")

    def act(self, request, target):  # pragma: no cover - overridden
        raise NotImplementedError

    def post(self, request, account_id):
        target = _target(account_id)
        extra = self.act(request, target) or {}
        return Response({**s.UserRowSerializer(_target(account_id)).data, **extra})


class SuspendUserView(_UserAction):
    @extend_schema(
        tags=TAGS["users"],
        summary="Suspend (signs them out everywhere)",
        request=s.SuspendSerializer,
    )
    def post(self, request, account_id):
        return super().post(request, account_id)

    def act(self, request, target):
        data = s.SuspendSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        users.suspend(
            target, by=self.account, reason=data.validated_data["reason"], request=request._request
        )


class ReactivateUserView(_UserAction):
    @extend_schema(tags=TAGS["users"], summary="Lift a suspension", request=None)
    def post(self, request, account_id):
        return super().post(request, account_id)

    def act(self, request, target):
        users.reactivate(target, by=self.account, request=request._request)


class ResetUserPasswordView(_UserAction):
    @extend_schema(tags=TAGS["users"], summary="Send them a password reset link", request=None)
    def post(self, request, account_id):
        return super().post(request, account_id)

    def act(self, request, target):
        how = users.send_password_reset(
            self.school, target, by=self.account, request=request._request
        )
        return {"sent_by": how}


class ResetUserTwoStepView(_UserAction):
    @extend_schema(tags=TAGS["users"], summary="Reset their two-step (lost phone)", request=None)
    def post(self, request, account_id):
        return super().post(request, account_id)

    def act(self, request, target):
        users.reset_two_step(target, by=self.account, request=request._request)


class ResendInvitationView(_UserAction):
    permission_required = ("users", "create")

    @extend_schema(tags=TAGS["users"], summary="Send the invitation again", request=None)
    def post(self, request, account_id):
        return super().post(request, account_id)

    def act(self, request, target):
        invitations.resend(self.school, target, by=request.user, request=request._request)


class BulkUserActionView(SchoolViewMixin, APIView):
    permission_required = ("users", "edit")

    @extend_schema(
        tags=TAGS["users"],
        summary="Reset password / suspend several people",
        request=s.BulkActionSerializer,
    )
    def post(self, request):
        data = s.BulkActionSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        ids = data.validated_data["ids"]
        found = {a.public_id: a for a in users.accounts().filter(public_id__in=ids)}
        results = users.bulk(
            self.school,
            data.validated_data["action"],
            [found[i] for i in ids if i in found],
            by=self.account,
            request=request._request,
        )
        results += [
            {"id": str(i), "ok": False, "error": "Not found."} for i in ids if i not in found
        ]
        return Response({"results": results, "done": sum(1 for r in results if r["ok"])})


# --- Roles & permissions (screen 04) ---------------------------------------------------------


def _role(key) -> Role:
    role = roles.with_counts().filter(key=key).first()
    if role is None:
        raise NotFoundError("That role doesn’t exist.")
    return role


class CatalogueView(SchoolViewMixin, APIView):
    permission_required = ("roles", "view")

    @extend_schema(tags=TAGS["roles"], summary="Modules, actions and data scopes for the matrix")
    def get(self, request):
        enabled = self.school.enabled_modules
        return Response(
            {
                "actions": [{"key": k, "label": v} for k, v in catalogue.ACTION_LABELS.items()],
                "modules": [
                    {
                        "key": m.key,
                        "label": m.label,
                        "group": m.group,
                        "actions": list(m.actions),
                        "optional": m.optional,
                        "enabled": catalogue.module_enabled(m.key, enabled),
                    }
                    for m in catalogue.MODULES
                ],
                "data_scopes": [{"key": k, "label": v} for k, v in catalogue.DATA_SCOPES.items()],
                "kinds": list(catalogue.KINDS),
            }
        )


class RoleListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("roles", "view"), "POST": ("roles", "create")}

    def _context(self):
        return {"enabled_modules": self.school.enabled_modules}

    @extend_schema(
        tags=TAGS["roles"], summary="Roles (screen 04)", responses=s.RoleSerializer(many=True)
    )
    def get(self, request):
        return Response(
            s.RoleSerializer(roles.with_counts(), many=True, context=self._context()).data
        )

    @extend_schema(
        tags=TAGS["roles"],
        summary="New role",
        request=s.RoleWriteSerializer,
        responses={201: s.RoleSerializer},
    )
    def post(self, request):
        data = s.RoleWriteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        role = roles.create(data.validated_data, by=request.user, request=request._request)
        return Response(
            s.RoleSerializer(_role(role.key), context=self._context()).data,
            status=status.HTTP_201_CREATED,
        )


class RoleDetailView(SchoolViewMixin, APIView):
    permission_required = {
        "GET": ("roles", "view"),
        "PATCH": ("roles", "edit"),
        "DELETE": ("roles", "delete"),
    }

    def _context(self):
        return {"enabled_modules": self.school.enabled_modules}

    @extend_schema(tags=TAGS["roles"], summary="One role", responses=s.RoleSerializer)
    def get(self, request, key):
        return Response(s.RoleSerializer(_role(key), context=self._context()).data)

    @extend_schema(
        tags=TAGS["roles"],
        summary="Save a role",
        request=s.RoleWriteSerializer,
        responses=s.RoleSerializer,
    )
    def patch(self, request, key):
        data = s.RoleWriteSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        roles.update(_role(key), data.validated_data, by=request.user, request=request._request)
        return Response(s.RoleSerializer(_role(key), context=self._context()).data)

    @extend_schema(
        tags=TAGS["roles"], summary="Delete a role (nobody may have it)", responses={204: None}
    )
    def delete(self, request, key):
        roles.delete(_role(key), by=request.user, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)
