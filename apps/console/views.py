from django.conf import settings
from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.errors import NotFoundError

from . import roles, totp
from .authentication import ConsoleViewMixin, staff_account_for
from .models import PlatformSettings, StaffAccount, StaffSetupLink
from .serializers import (
    InvitationSerializer,
    InviteSerializer,
    MeSerializer,
    PlatformSettingsSerializer,
    RoleSerializer,
    SetupCompleteSerializer,
    SetupTokenSerializer,
    SignInSerializer,
    TeamMemberSerializer,
)
from .services import auth, platform_settings, setup, team

TAGS = {
    "auth": ["Console · sign-in"],
    "team": ["Console · team"],
    "settings": ["Console · settings"],
}


def _signed_in_response(request, account: StaffAccount, status_code=status.HTTP_200_OK):
    return Response(
        {"staff": MeSerializer(account).data, "csrf_token": get_token(request._request)},
        status=status_code,
    )


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]

    @extend_schema(tags=TAGS["auth"], summary="Get a CSRF token (also set as a cookie)")
    def get(self, request):
        return Response({"csrf_token": get_token(request._request)})


@method_decorator(csrf_protect, name="dispatch")
class SignInView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "console_sign_in"

    @extend_schema(
        tags=TAGS["auth"],
        summary="Sign in with password and authenticator code",
        request=SignInSerializer,
    )
    def post(self, request):
        data = SignInSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        account = auth.sign_in(request, **data.validated_data)
        return _signed_in_response(request, account)


@method_decorator(csrf_protect, name="dispatch")
class SignOutView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]

    @extend_schema(tags=TAGS["auth"], summary="Sign out", request=None, responses={204: None})
    def post(self, request):
        auth.sign_out(request, staff_account_for(request._request.user))
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(ConsoleViewMixin, APIView):
    @extend_schema(tags=TAGS["auth"], summary="The signed-in staff member", responses=MeSerializer)
    def get(self, request):
        return Response(MeSerializer(self.staff).data)


@method_decorator(csrf_protect, name="dispatch")
class SetupInspectView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "console_setup"

    @extend_schema(tags=TAGS["auth"], summary="Open a setup link", request=SetupTokenSerializer)
    def post(self, request):
        data = SetupTokenSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        link, secret = setup.inspect(data.validated_data["token"])
        return Response(
            {
                "purpose": link.purpose,
                "email": link.email,
                "full_name": link.full_name,
                "role": link.role,
                "role_label": roles.role_label(link.role),
                "expires_at": link.expires_at,
                "authenticator": {
                    "secret": secret,
                    "otpauth_uri": totp.provisioning_uri(
                        secret, account=link.email, issuer=settings.PRODUCT_NAME
                    ),
                },
            }
        )


@method_decorator(csrf_protect, name="dispatch")
class SetupCompleteView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "console_setup"

    @extend_schema(
        tags=TAGS["auth"],
        summary="Finish a setup link and sign in",
        request=SetupCompleteSerializer,
    )
    def post(self, request):
        data = SetupCompleteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        account = setup.complete(request, **data.validated_data)
        return _signed_in_response(request, account, status.HTTP_201_CREATED)


def _member(public_id) -> StaffAccount:
    account = StaffAccount.objects.select_related("user").filter(public_id=public_id).first()
    if account is None:
        raise NotFoundError("That team member doesn’t exist.")
    return account


class TeamView(ConsoleViewMixin, APIView):
    permission_required = roles.TEAM_VIEW

    @extend_schema(tags=TAGS["team"], summary="Team members and open invitations")
    def get(self, request):
        members = StaffAccount.objects.select_related("user").order_by(
            "-is_active", "user__full_name"
        )
        invitations = (
            StaffSetupLink.objects.select_related("created_by")
            .filter(
                purpose=StaffSetupLink.Purpose.INVITE,
                used_at__isnull=True,
                revoked_at__isnull=True,
            )
            .order_by("-created_at")
        )
        return Response(
            {
                "members": TeamMemberSerializer(members, many=True).data,
                "invitations": InvitationSerializer(invitations, many=True).data,
                "roles": [
                    {"role": key, "label": info.label, "can_do": info.summary}
                    for key, info in roles.ROLES.items()
                ],
            }
        )


class TeamMemberView(ConsoleViewMixin, APIView):
    permission_required = roles.TEAM_MANAGE

    @extend_schema(
        tags=TAGS["team"],
        summary="Change a member's role",
        request=RoleSerializer,
        responses=TeamMemberSerializer,
    )
    def patch(self, request, member_id):
        data = RoleSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        account = team.change_role(
            _member(member_id), data.validated_data["role"], by=self.staff, request=request
        )
        return Response(TeamMemberSerializer(account).data)


class TeamMemberActionView(ConsoleViewMixin, APIView):
    permission_required = roles.TEAM_MANAGE
    member_action = ""

    @extend_schema(tags=TAGS["team"], request=None, responses=TeamMemberSerializer)
    def post(self, request, member_id):
        account = _member(member_id)
        if self.member_action == "deactivate":
            account = team.deactivate(account, by=self.staff, request=request)
        elif self.member_action == "reactivate":
            account = team.reactivate(account, by=self.staff, request=request)
        elif self.member_action == "unlock":
            account = team.unlock(account, by=self.staff, request=request)
        elif self.member_action == "reset-two-step":
            if account.pk == self.staff.pk:
                raise team.CannotChangeSelf()
            setup.reset_two_step(account, by=self.staff, request=request)
            account.refresh_from_db()
        return Response(TeamMemberSerializer(account).data)


class InvitationsView(ConsoleViewMixin, APIView):
    permission_required = roles.TEAM_MANAGE

    @extend_schema(
        tags=TAGS["team"],
        summary="Invite a team member",
        request=InviteSerializer,
        responses={201: InvitationSerializer},
    )
    def post(self, request):
        data = InviteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        link = setup.invite(**data.validated_data, by=self.staff, request=request)
        return Response(InvitationSerializer(link).data, status=status.HTTP_201_CREATED)


def _invitation(public_id) -> StaffSetupLink:
    link = StaffSetupLink.objects.filter(
        public_id=public_id, purpose=StaffSetupLink.Purpose.INVITE
    ).first()
    if link is None:
        raise NotFoundError("That invitation doesn’t exist.")
    return link


class InvitationView(ConsoleViewMixin, APIView):
    permission_required = roles.TEAM_MANAGE

    @extend_schema(tags=TAGS["team"], summary="Revoke an invitation", responses={204: None})
    def delete(self, request, invitation_id):
        setup.revoke(_invitation(invitation_id), by=self.staff, request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class InvitationResendView(ConsoleViewMixin, APIView):
    permission_required = roles.TEAM_MANAGE

    @extend_schema(
        tags=TAGS["team"],
        summary="Send an invitation again (new link)",
        request=None,
        responses=InvitationSerializer,
    )
    def post(self, request, invitation_id):
        link = setup.resend(_invitation(invitation_id), by=self.staff, request=request)
        return Response(InvitationSerializer(link).data)


class PlatformSettingsView(ConsoleViewMixin, APIView):
    permission_required = {"GET": roles.SETTINGS_VIEW, "PATCH": roles.SETTINGS_MANAGE}

    @extend_schema(
        tags=TAGS["settings"], summary="Platform settings", responses=PlatformSettingsSerializer
    )
    def get(self, request):
        return Response(PlatformSettingsSerializer(PlatformSettings.load()).data)

    @extend_schema(
        tags=TAGS["settings"],
        summary="Change platform settings",
        request=PlatformSettingsSerializer,
        responses=PlatformSettingsSerializer,
    )
    def patch(self, request):
        current = PlatformSettings.load()
        data = PlatformSettingsSerializer(current, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        updated = platform_settings.update(
            dict(data.validated_data), by=self.staff, request=request
        )
        return Response(PlatformSettingsSerializer(updated).data)


class SystemHealthView(ConsoleViewMixin, APIView):
    permission_required = roles.SETTINGS_VIEW

    @extend_schema(tags=["Console · settings"], summary="Is the platform ready? (?probe=1)")
    def get(self, request):
        from apps.core import readiness

        probe = request.query_params.get("probe") == "1"
        return Response(readiness.report(probe=probe))
