"""Support tools API.

Console (/api/v1/console/schools/<id>/…):
- support/                       GET the school's support sessions, POST ask to sign in
- support/<session>/open/        POST a one-time link that signs the browser in to the school
- support/<session>/end/         POST end it now
- admins/                        GET the school's admins
- admins/<account>/reset-password/  POST send a reset link (email and SMS), sign them out
- usage/                         GET the Usage card (?fresh=1 to count again)

A school's (its own address):
- settings/support-access/                    GET requests, open sessions and history
- settings/support-access/<session>/approve/  POST (School Admins and Super Admins)
- settings/support-access/<session>/decline/  POST {note}
- settings/support-access/<session>/end/      POST
- auth/support/enter/                         POST {ticket}: the support person arrives
"""

from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import PublicSchoolView, SchoolViewMixin
from apps.access.permissions import ADMIN_ROLE_KEYS
from apps.console import roles
from apps.console.authentication import ConsoleViewMixin
from apps.core.errors import NotFoundError
from apps.tenancy.models import School

from . import services, tools
from .models import SupportSession

TAGS = ["Console · support"]
SCHOOL_TAGS = ["Support access"]


def _school(public_id) -> School:
    found = (
        School.objects.select_related("database_server", "subscription__plan")
        .filter(public_id=public_id)
        .first()
    )
    if found is None:
        raise NotFoundError("That school doesn’t exist.")
    return found


def _session(school, session_id) -> SupportSession:
    found = (
        SupportSession.objects.select_related("staff__user", "school")
        .filter(school=school, public_id=session_id)
        .first()
    )
    if found is None:
        raise NotFoundError("We couldn’t find that support session.")
    return found


class SupportListView(ConsoleViewMixin, APIView):
    permission_required = {"GET": roles.SCHOOLS_VIEW, "POST": roles.SUPPORT_SIGN_IN}

    @extend_schema(tags=TAGS, summary="A school's support sign-ins, and whether you may ask")
    def get(self, request, school_id):
        school = _school(school_id)
        queryset = SupportSession.objects.select_related("staff__user").filter(school=school)
        services.tidy(queryset)
        policy = services.policy()
        return Response(
            {
                "may_request": services.may_request(self.staff) and school.is_servable,
                "needs_approval": policy["needs_approval"],
                "super_admin_only": policy["super_admin_only"],
                "my_staff_id": str(self.staff.public_id),
                "sessions": [
                    {**services.session_data(s), "mine": s.staff_id == self.staff.pk}
                    for s in queryset[:10]
                ],
            }
        )

    @extend_schema(tags=TAGS, summary="Ask to sign in to the school as support ({reason})")
    def post(self, request, school_id):
        school = _school(school_id)
        session = services.request_access(
            school, self.staff, request.data.get("reason", ""), request=request
        )
        return Response(
            {**services.session_data(session), "mine": True}, status=status.HTTP_201_CREATED
        )


class SupportActionView(ConsoleViewMixin, APIView):
    permission_required = roles.SUPPORT_SIGN_IN
    action_name = ""

    @extend_schema(tags=TAGS, summary="open (a one-time sign-in link) or end")
    def post(self, request, school_id, session_id):
        session = _session(_school(school_id), session_id)
        if self.action_name == "open":
            return Response({"url": services.open_url(session, self.staff)})
        if session.staff_id != self.staff.pk and self.staff.role != roles.SUPER_ADMIN:
            raise exceptions.PermissionDenied("Only the person who asked can end it.")
        services.end(
            session, by_name=self.staff.user.full_name, actor=self.staff.user, request=request
        )
        return Response({**services.session_data(session), "mine": True})


class AdminsView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_VIEW

    @extend_schema(tags=TAGS, summary="The school's School Admins and Super Admins")
    def get(self, request, school_id):
        school = _school(school_id)
        if not school.is_servable:
            return Response({"available": False, "admins": []})
        return Response({"available": True, "admins": tools.school_admins(school)})


class AdminResetView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOL_ADMINS_RESET

    @extend_schema(tags=TAGS, summary="Send a school admin a password reset link")
    def post(self, request, school_id, account_id):
        school = _school(school_id)
        sent = tools.reset_admin_password(school, account_id, staff=self.staff, request=request)
        return Response({"sent_by": sent})


class UsageView(ConsoleViewMixin, APIView):
    permission_required = roles.SCHOOLS_VIEW

    @extend_schema(tags=TAGS, summary="The Usage card: SMS, storage, accounts, students")
    def get(self, request, school_id):
        school = _school(school_id)
        if not school.is_servable:
            return Response({"available": False})
        found = tools.usage(school, fresh=request.query_params.get("fresh") == "1")
        return Response({"available": True, **found})


# --- the school's side ---------------------------------------------------------------------------


class SchoolSide(SchoolViewMixin):
    def check_admin(self):
        if self.account.role.key not in ADMIN_ROLE_KEYS:
            raise exceptions.PermissionDenied(
                "Only School Admins and Super Admins answer support requests."
            )


class SupportAccessView(SchoolSide, APIView):
    permission_required = ("settings", "view")

    @extend_schema(tags=SCHOOL_TAGS, summary="KenteEdu support's requests and visits")
    def get(self, request):
        queryset = services.for_school(self.school.pk)
        services.tidy(queryset)
        rows = list(queryset[:30])
        return Response(
            {
                "can_answer": self.account.role.key in ADMIN_ROLE_KEYS,
                "waiting": [services.session_data(s) for s in rows if s.status == "requested"],
                "open": [
                    services.session_data(s) for s in rows if s.status in ("approved", "active")
                ],
                "history": [
                    services.session_data(s)
                    for s in rows
                    if s.status not in ("requested", "approved", "active")
                ],
            }
        )


class SupportAnswerView(SchoolSide, APIView):
    permission_required = ("settings", "view")
    action_name = ""

    @extend_schema(tags=SCHOOL_TAGS, summary="approve, decline ({note}) or end")
    def post(self, request, session_id):
        self.check_admin()
        session = services.find_for_school(self.school.pk, session_id)
        if self.action_name == "approve":
            session = services.approve(session, account=self.account, request=request)
        elif self.action_name == "decline":
            session = services.decline(
                session, account=self.account, note=request.data.get("note", ""), request=request
            )
        else:
            from apps.audit.services import record_event

            session = services.end(session, by_name=self.account.user.full_name)
            record_event(
                "support.ended",
                actor=self.account.user,
                target=self.account,
                summary=f"Ended {session.staff.user.full_name}’s support access",
                request=request,
            )
        return Response(services.session_data(session))


@method_decorator(csrf_protect, name="dispatch")
class SupportEnterView(PublicSchoolView, APIView):
    permission_classes = [AllowAny]

    @extend_schema(tags=SCHOOL_TAGS, summary="Sign in as KenteEdu support with a console link")
    def post(self, request):
        services.enter(request, self.school, request.data.get("ticket", ""))
        return Response({"status": "signed_in"})
