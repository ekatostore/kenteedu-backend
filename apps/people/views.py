"""People API (school addresses only): students, guardians, staff, subjects & teaching
assignments, the student import and CSV exports (screens 05/01–05/11, 06/03).

Every list goes through apps.people.services.scope, so a teacher sees their own classes and a
parent their own children — whatever the URL asks for."""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.academics.models import ClassSubject, SchoolClass, Subject
from apps.academics.services import subjects as subject_service
from apps.access import permissions as catalogue
from apps.access.authentication import SchoolViewMixin
from apps.access.services import invitations
from apps.core.csvexport import csv_rows
from apps.core.errors import ApiError, NotFoundError

from . import serializers as s
from .models import Enrollment, Guardian, Staff, Student, StudentGuardian, StudentImport
from .services import exports, guardians, imports, scope, staff, students

TAGS = {
    "students": ["School · students"],
    "guardians": ["School · guardians"],
    "staff": ["School · staff"],
    "subjects": ["School · subjects"],
    "import": ["School · student import"],
}


def _get(queryset, public_id, message: str):
    found = queryset.filter(public_id=public_id).first()
    if found is None:
        raise NotFoundError(message)
    return found


def _can(view, module: str, action: str) -> bool:
    return catalogue.allows(
        view.account.permission_map(), module, action, view.school.enabled_modules
    )


def _classes_for(student_ids) -> dict:
    year = students.current_year()
    if year is None:
        return {}
    return {
        e.student_id: e.school_class
        for e in Enrollment.objects.select_related("school_class__level").filter(
            year=year, student_id__in=student_ids
        )
    }


# --- students ---------------------------------------------------------------------------------


def _list_figures(view, ids: list[int]) -> dict:
    """The Students list's Attendance and Fees columns (G4), for one page: this term's
    attendance rate (with attendance.view) and what's owing on issued invoices (whole-school
    staff with fees.view, Fees on)."""
    from decimal import Decimal

    from django.db.models import F, Sum
    from django.utils import timezone

    from apps.attendance import services as attendance

    found = {"attendance": False, "fees": False, "rates": {}, "balances": {}}
    if _can(view, "attendance", "view"):
        found["attendance"] = True
        term = attendance.term_on(timezone.localdate())
        if term is not None and ids:
            rates = attendance.rates_by_student(
                attendance.submitted_marks(term).filter(student_id__in=ids)
            )
            found["rates"] = {pk: value["rate"] for pk, value in rates.items()}
    whole = view.account.role.data_scope == "all" or view.account.role.is_system
    if whole and _can(view, "fees", "view"):
        from apps.fees.models import Invoice

        found["fees"] = True
        rows = (
            Invoice.objects.filter(student_id__in=ids, state=Invoice.State.ISSUED)
            .values("student_id")
            .annotate(owing=Sum(F("total") - F("paid")))
        )
        found["balances"] = {
            r["student_id"]: str(
                max(r["owing"] or Decimal("0"), Decimal("0")).quantize(Decimal("0.01"))
            )
            for r in rows
        }
        found["balances"].update({pk: "0.00" for pk in ids if pk not in found["balances"]})
    return found


class StudentListView(SchoolViewMixin, ListAPIView):
    permission_required = {"GET": ("students", "view"), "POST": ("students", "create")}
    serializer_class = s.StudentRowSerializer

    def get_queryset(self):
        return students.search(scope.students_for(self.account), self.request.query_params)

    @extend_schema(
        tags=TAGS["students"],
        summary="Students (05/01)",
        parameters=[
            OpenApiParameter("q", description="Name or admission number"),
            OpenApiParameter("status", enum=[*Student.Status.values, "left", "all"]),
            OpenApiParameter("gender", enum=["male", "female"]),
            OpenApiParameter("class", description="Class id"),
            OpenApiParameter("level", description="Grade level id"),
        ],
    )
    def get(self, request, *args, **kwargs):
        page = self.paginate_queryset(self.get_queryset())
        ids = [student.pk for student in page]
        classes = _classes_for(ids)
        data = s.StudentRowSerializer(page, many=True, context={"classes": classes}).data
        figures = _list_figures(self, ids)
        for row, pk in zip(data, ids, strict=True):
            row["attendance_rate"] = figures["rates"].get(pk) if figures["attendance"] else None
            row["fees_balance"] = figures["balances"].get(pk) if figures["fees"] else None
        response = self.get_paginated_response(data)
        response.data["columns"] = {"attendance": figures["attendance"], "fees": figures["fees"]}
        return response

    @extend_schema(
        tags=TAGS["students"],
        summary="Enroll a student (05/03)",
        request=s.StudentInputSerializer,
        responses={201: s.StudentSerializer},
    )
    def post(self, request):
        data = s.StudentInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = dict(data.validated_data)
        if "health" in values and not _can(self, "health", "create"):
            values.pop("health")
        student = students.enroll(
            values, by=request.user, request=request._request, draft=values.pop("draft", False)
        )
        return Response(self._profile(student), status=status.HTTP_201_CREATED)

    def _profile(self, student):
        return s.StudentSerializer(
            student, context={"show_health": _can(self, "health", "view")}
        ).data


class StudentStatsView(SchoolViewMixin, APIView):
    permission_required = ("students", "view")

    @extend_schema(tags=TAGS["students"], summary="The figures above the Students list")
    def get(self, request):
        return Response(students.stats(scope.students_for(self.account)))


class StudentDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("students", "view"), "PATCH": ("students", "edit")}

    def _student(self, student_id):
        queryset = (
            scope.students_for(self.account)
            .select_related("health")
            .prefetch_related("guardian_links__guardian__account")
        )
        return _get(queryset, student_id, "We couldn’t find that student.")

    @extend_schema(
        tags=TAGS["students"], summary="Student profile (05/02)", responses=s.StudentSerializer
    )
    def get(self, request, student_id):
        student = self._student(student_id)
        data = s.StudentSerializer(student, context={"show_health": _can(self, "health", "view")})
        leads = scope.leads_student(self.account, student)
        # A subject teacher sees the profile and guardians; attendance and all results are
        # the class teacher's (and whole-school staff's).
        return Response({**data.data, "access": {"attendance": leads, "results": leads}})

    @extend_schema(
        tags=TAGS["students"],
        summary="Change a student",
        request=s.StudentUpdateSerializer,
        responses=s.StudentSerializer,
    )
    def patch(self, request, student_id):
        student = self._student(student_id)
        if student.status not in {Student.Status.ACTIVE, Student.Status.PENDING}:
            raise ApiError(
                "Students who left are read-only. Restore them to make changes.", code="read_only"
            )
        data = s.StudentUpdateSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        values = dict(data.validated_data)
        if "health" in values and not _can(self, "health", "edit"):
            raise ApiError("You can’t change health records.", code="permission_denied", status=403)
        students.update(student, values, by=request.user, request=request._request)
        return Response(
            s.StudentSerializer(
                self._student(student_id), context={"show_health": _can(self, "health", "view")}
            ).data
        )


class StudentLeaveView(StudentDetailView):
    permission_required = ("students", "edit")

    @extend_schema(
        tags=TAGS["students"],
        summary="Transfer or withdraw (05/09)",
        request=s.LeaveSerializer,
        responses=s.StudentSerializer,
    )
    def post(self, request, student_id):
        student = self._student(student_id)
        data = s.LeaveSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        students.leave(student, data.validated_data, by=request.user, request=request._request)
        return Response(s.StudentSerializer(self._student(student_id)).data)


class StudentRestoreView(StudentDetailView):
    permission_required = ("students", "edit")

    @extend_schema(
        tags=TAGS["students"],
        summary="Restore a student who left",
        request=None,
        responses=s.StudentSerializer,
    )
    def post(self, request, student_id):
        student = students.restore(
            self._student(student_id), by=request.user, request=request._request
        )
        return Response(s.StudentSerializer(student).data)


class StudentGuardiansView(StudentDetailView):
    permission_required = {"GET": ("guardians", "view"), "POST": ("guardians", "create")}

    @extend_schema(
        tags=TAGS["students"],
        summary="A student's guardians",
        responses=s.StudentGuardianSerializer(many=True),
    )
    def get(self, request, student_id):
        student = self._student(student_id)
        return Response(s.StudentGuardianSerializer(student.guardian_links.all(), many=True).data)

    @extend_schema(
        tags=TAGS["students"],
        summary="Link a guardian (new or existing)",
        request=s.LinkInputSerializer,
        responses={201: s.StudentGuardianSerializer},
    )
    def post(self, request, student_id):
        student = self._student(student_id)
        data = s.LinkInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        link = guardians.attach(
            student, data.validated_data, by=request.user, request=request._request
        )
        return Response(s.StudentGuardianSerializer(link).data, status=status.HTTP_201_CREATED)


class StudentGuardianDetailView(StudentDetailView):
    permission_required = {"PATCH": ("guardians", "edit"), "DELETE": ("guardians", "delete")}

    def _link(self, student_id, link_id):
        student = self._student(student_id)
        link = (
            StudentGuardian.objects.select_related("guardian", "student")
            .filter(student=student, pk=link_id)
            .first()
        )
        if link is None:
            raise NotFoundError("That guardian isn’t linked to this student.")
        return link

    @extend_schema(
        tags=TAGS["students"],
        summary="Change relationship / primary contact",
        request=s.LinkUpdateSerializer,
        responses=s.StudentGuardianSerializer,
    )
    def patch(self, request, student_id, link_id):
        link = self._link(student_id, link_id)
        data = s.LinkUpdateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        guardians.update_link(link, data.validated_data, by=request.user, request=request._request)
        link.refresh_from_db()
        return Response(s.StudentGuardianSerializer(link).data)

    @extend_schema(tags=TAGS["students"], summary="Unlink a guardian", responses={204: None})
    def delete(self, request, student_id, link_id):
        guardians.unlink(self._link(student_id, link_id), by=request.user, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class StudentExportView(SchoolViewMixin, APIView):
    permission_required = ("students", "export")

    @extend_schema(
        tags=TAGS["students"],
        summary="Export students (CSV, same filters as the list)",
        responses={(200, "text/csv"): bytes},
    )
    def get(self, request):
        queryset = students.search(scope.students_for(self.account), request.query_params)
        return exports.students(
            queryset, year=students.current_year(), by=request.user, request=request._request
        )


class ClassOptionsView(SchoolViewMixin, APIView):
    """Classes for the enrollment form, with free places."""

    permission_required = ("students", "view")

    @extend_schema(tags=TAGS["students"], summary="Classes with free places")
    def get(self, request):
        year = students.current_year()
        rows = []
        for school_class in SchoolClass.objects.select_related("level"):
            taken = students.enrolled_count(school_class, year) if year else 0
            rows.append(
                {
                    "id": str(school_class.public_id),
                    "name": school_class.name,
                    "level": school_class.level.name,
                    "capacity": school_class.capacity,
                    "enrolled": taken,
                    "free": max(school_class.capacity - taken, 0),
                }
            )
        return Response({"results": rows})


# --- guardians --------------------------------------------------------------------------------


def _guardian_context(view) -> dict:
    if view.account.role.data_scope == "all":
        return {}
    return {"visible_students": set(scope.students_for(view.account).values_list("id", flat=True))}


class GuardianListView(SchoolViewMixin, ListAPIView):
    permission_required = {"GET": ("guardians", "view"), "POST": ("guardians", "create")}
    serializer_class = s.GuardianSerializer

    def get_queryset(self):
        queryset = guardians.search(scope.guardians_for(self.account), self.request.query_params)
        return queryset.select_related("account").prefetch_related("child_links__student")

    def get_serializer_context(self):
        return {**super().get_serializer_context(), **_guardian_context(self)}

    @extend_schema(
        tags=TAGS["guardians"],
        summary="Parents & guardians (05/06)",
        parameters=[
            OpenApiParameter("q", description="Name, phone, email or a child"),
            OpenApiParameter("portal", enum=["active", "invited", "none"]),
        ],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(
        tags=TAGS["guardians"],
        summary="Add parent / guardian (05/11)",
        request=s.LinkInputSerializer,
        responses={201: s.GuardianSerializer},
    )
    def post(self, request):
        data = s.LinkInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = dict(data.validated_data)
        targets = [
            _get(scope.students_for(self.account), sid, "We couldn’t find one of the students.")
            for sid in values.pop("students", [])
        ]
        if not targets:
            raise ApiError(
                "Link the guardian to at least one student.",
                code="invalid",
                extra={"students": ["Choose at least one student."]},
            )
        invite = values.pop("invite_to_portal", False)
        guardian = values.get("guardian")
        if guardian is None:
            guardian, _ = guardians.find_or_create(values.pop("new"), by=request.user)
            values["guardian"] = guardian
        for student in targets:
            if not StudentGuardian.objects.filter(student=student, guardian=guardian).exists():
                guardians.attach(student, values, by=request.user, request=request._request)
        if invite:
            guardians.invite(
                guardian, school=self.school, by=request.user, request=request._request
            )
        guardian = Guardian.objects.select_related("account").get(pk=guardian.pk)
        return Response(s.GuardianSerializer(guardian).data, status=status.HTTP_201_CREATED)


class GuardianStatsView(SchoolViewMixin, APIView):
    permission_required = ("guardians", "view")

    @extend_schema(tags=TAGS["guardians"], summary="Guardian counts by portal status")
    def get(self, request):
        queryset = scope.guardians_for(self.account)
        return Response(
            {
                "guardians": queryset.count(),
                "portal_active": queryset.filter(account__status="active").count(),
                "invited": queryset.filter(account__status="invited").count(),
                "not_invited": queryset.exclude(account__status__in=["active", "invited"]).count(),
            }
        )


class GuardianDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("guardians", "view"), "PATCH": ("guardians", "edit")}

    def _guardian(self, guardian_id):
        queryset = (
            scope.guardians_for(self.account)
            .select_related("account")
            .prefetch_related("child_links__student")
        )
        return _get(queryset, guardian_id, "We couldn’t find that guardian.")

    @extend_schema(tags=TAGS["guardians"], summary="A guardian", responses=s.GuardianSerializer)
    def get(self, request, guardian_id):
        return Response(
            s.GuardianSerializer(self._guardian(guardian_id), context=_guardian_context(self)).data
        )

    @extend_schema(
        tags=TAGS["guardians"],
        summary="Change a guardian",
        request=s.GuardianUpdateSerializer,
        responses=s.GuardianSerializer,
    )
    def patch(self, request, guardian_id):
        guardian = self._guardian(guardian_id)
        data = s.GuardianUpdateSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        guardians.update(guardian, data.validated_data, by=request.user, request=request._request)
        return Response(
            s.GuardianSerializer(self._guardian(guardian_id), context=_guardian_context(self)).data
        )


class GuardianInviteView(SchoolViewMixin, APIView):
    """Invite to the parent portal (SMS, and email when they have one)."""

    permission_required = ("guardians", "edit")

    @extend_schema(
        tags=TAGS["guardians"],
        summary="Invite guardians to the parent portal",
        request={
            "application/json": {
                "type": "object",
                "properties": {
                    "guardians": {"type": "array", "items": {"type": "string", "format": "uuid"}}
                },
            }
        },
    )
    def post(self, request):
        ids = request.data.get("guardians") or []
        if not isinstance(ids, list) or not ids or len(ids) > 500:
            raise ApiError("Choose up to 500 guardians.", code="invalid")
        found = list(
            scope.guardians_for(self.account)
            .select_related("account")
            .filter(public_id__in=[str(i) for i in ids])
        )
        return Response(
            guardians.invite_many(
                found, school=self.school, by=request.user, request=request._request
            )
        )


class GuardianExportView(SchoolViewMixin, APIView):
    permission_required = ("guardians", "export")

    @extend_schema(
        tags=TAGS["guardians"],
        summary="Export guardians (CSV)",
        responses={(200, "text/csv"): bytes},
    )
    def get(self, request):
        queryset = guardians.search(scope.guardians_for(self.account), request.query_params)
        return exports.guardians(queryset, by=request.user, request=request._request)


# --- staff ------------------------------------------------------------------------------------


def _staff_queryset(view):
    """Staff with "self" scope (a student or parent) see nobody; the rest see all staff."""
    from apps.campuses.services import limit_staff

    if view.account.role.data_scope in {"self", "own_children"}:
        return Staff.objects.none()
    return limit_staff(view.account, Staff.objects.select_related("department", "account__role"))


class StaffListView(SchoolViewMixin, ListAPIView):
    permission_required = {"GET": ("staff", "view"), "POST": ("staff", "create")}
    serializer_class = s.StaffRowSerializer

    def get_queryset(self):
        return staff.search(self.request.query_params).filter(
            pk__in=_staff_queryset(self).values("pk")
        )

    @extend_schema(
        tags=TAGS["staff"],
        summary="Teachers & staff (05/04)",
        parameters=[
            OpenApiParameter(
                "tab", enum=["all", "teaching", "non_teaching", "invitations", "former"]
            ),
            OpenApiParameter("department"),
            OpenApiParameter("role"),
            OpenApiParameter("q"),
        ],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(
        tags=TAGS["staff"],
        summary="Add staff (05/05)",
        request=s.StaffInputSerializer,
        responses={201: s.StaffSerializer},
    )
    def post(self, request):
        data = s.StaffInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = dict(data.validated_data)
        if values.get("role") is not None and not _can(self, "users", "create"):
            raise ApiError(
                "Inviting people to sign in needs the Users permission.",
                code="permission_denied",
                status=403,
            )
        if (values.get("extra_permissions") or values.get("removed_permissions")) and not _can(
            self, "roles", "edit"
        ):
            raise ApiError(
                "Changing someone’s permissions needs the Roles & permissions right.",
                code="permission_denied",
                status=403,
            )
        person = staff.create(self.school, values, by=request.user, request=request._request)
        return Response(
            s.StaffSerializer(person, context=self._context()).data, status=status.HTTP_201_CREATED
        )

    def _context(self):
        return {
            "show_sensitive": _can(self, "staff", "edit"),
            "enabled_modules": self.school.enabled_modules,
        }


class StaffCountsView(SchoolViewMixin, APIView):
    permission_required = ("staff", "view")

    @extend_schema(tags=TAGS["staff"], summary="Tab counts on the staff list")
    def get(self, request):
        return Response(staff.counts())


def _check_tweaks(view, person) -> None:
    """Giving or taking away single permissions (G4) is like editing a role: it needs Users
    and Roles & permissions, never on yourself (no one widens their own access) and never on
    the Super Admin, who can always do everything."""
    if not (_can(view, "users", "edit") and _can(view, "roles", "edit")):
        raise ApiError(
            "Changing someone’s permissions needs the Users and Roles & permissions rights.",
            code="permission_denied",
            status=403,
        )
    if person.account_id is None:
        raise ApiError("Invite them to sign in first.", code="no_account")
    if person.account_id == view.account.pk:
        raise ApiError("You can’t change your own permissions.", code="own_permissions", status=403)
    if person.account.role.is_system:
        raise ApiError("The Super Admin can always do everything.", code="role_locked", status=403)


class StaffDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("staff", "view"), "PATCH": ("staff", "edit")}

    def _staff(self, staff_id):
        return _get(_staff_queryset(self), staff_id, "We couldn’t find that staff member.")

    def _context(self):
        return {
            "show_sensitive": _can(self, "staff", "edit"),
            "enabled_modules": self.school.enabled_modules,
        }

    @extend_schema(tags=TAGS["staff"], summary="Staff profile (05/10)", responses=s.StaffSerializer)
    def get(self, request, staff_id):
        return Response(s.StaffSerializer(self._staff(staff_id), context=self._context()).data)

    @extend_schema(
        tags=TAGS["staff"],
        summary="Change a staff member",
        request=s.StaffUpdateSerializer,
        responses=s.StaffSerializer,
    )
    def patch(self, request, staff_id):
        person = self._staff(staff_id)
        data = s.StaffUpdateSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        values = dict(data.validated_data)
        if "extra_permissions" in values or "removed_permissions" in values:
            _check_tweaks(self, person)
        staff.update(person, values, by=request.user, request=request._request)
        return Response(s.StaffSerializer(self._staff(staff_id), context=self._context()).data)


class StaffStatusView(StaffDetailView):
    permission_required = ("staff", "edit")

    @extend_schema(
        tags=TAGS["staff"],
        summary="Active / on leave / former staff",
        request=s.StaffStatusSerializer,
        responses=s.StaffSerializer,
    )
    def post(self, request, staff_id):
        person = self._staff(staff_id)
        data = s.StaffStatusSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        if person.account_id == self.account.pk and data.validated_data["status"] == "former":
            raise ApiError("You can’t mark yourself as former staff.", code="forbidden", status=403)
        staff.set_status(
            person, data.validated_data["status"], by=request.user, request=request._request
        )
        return Response(s.StaffSerializer(self._staff(staff_id), context=self._context()).data)


class StaffAccountView(StaffDetailView):
    """ "Create account" for a staff member saved without one."""

    permission_required = ("users", "create")

    @extend_schema(
        tags=TAGS["staff"],
        summary="Invite a staff member to sign in",
        request=s.AccountForStaffSerializer,
        responses={201: s.StaffSerializer},
    )
    def post(self, request, staff_id):
        person = self._staff(staff_id)
        if person.account_id:
            raise ApiError(f"{person.full_name} already has an account.", code="has_account")
        data = s.AccountForStaffSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        if values["role"].kind != "staff":
            raise ApiError(
                "Choose a staff role.", code="invalid", extra={"role": ["Choose a staff role."]}
            )
        account = invitations.invite(
            self.school,
            invitations.Invitee(
                person.full_name,
                person.email or person.phone,
                values["role"],
                phone=person.phone if person.email else "",
            ),
            by=request.user,
            send_email=values["send_email"],
            send_sms=values["send_sms"],
            require_two_step=values["require_two_step"],
            request=request._request,
        )
        Staff.objects.filter(pk=person.pk).update(account=account)
        return Response(
            s.StaffSerializer(self._staff(staff_id), context=self._context()).data,
            status=status.HTTP_201_CREATED,
        )


class StaffExportView(SchoolViewMixin, APIView):
    permission_required = ("staff", "export")

    @extend_schema(
        tags=TAGS["staff"],
        summary="Export staff (CSV, same filters as the list)",
        responses={(200, "text/csv"): bytes},
    )
    def get(self, request):
        queryset = staff.search(request.query_params).filter(
            pk__in=_staff_queryset(self).values("pk")
        )
        return exports.staff(queryset, by=request.user, request=request._request)


class TeacherOptionsView(SchoolViewMixin, APIView):
    """Teaching staff for assignment pickers."""

    permission_required = ("subjects", "view")

    @extend_schema(tags=TAGS["subjects"], summary="Teachers to choose from")
    def get(self, request):
        rows = Staff.objects.filter(staff_type="teaching").exclude(status="former")
        return Response(
            {
                "results": [
                    {
                        "id": str(t.public_id),
                        "full_name": t.full_name,
                        "status": t.status,
                        "load": subject_service.teaching_load(t)["periods"],
                    }
                    for t in rows
                ]
            }
        )


# --- subjects & assignments -------------------------------------------------------------------


class SubjectListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("subjects", "view"), "POST": ("subjects", "create")}

    @extend_schema(
        tags=TAGS["subjects"], summary="Subjects (06/03)", responses=s.SubjectSerializer(many=True)
    )
    def get(self, request):
        from apps.academics.templates import SUBJECT_TEMPLATES

        return Response(
            {
                "results": s.SubjectSerializer(subject_service.catalogue(), many=True).data,
                "templates": [
                    {"key": k, "label": v["label"]} for k, v in SUBJECT_TEMPLATES.items()
                ],
            }
        )

    @extend_schema(
        tags=TAGS["subjects"],
        summary="Add a subject",
        request=s.SubjectInputSerializer,
        responses={201: s.SubjectSerializer},
    )
    def post(self, request):
        data = s.SubjectInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        subject = subject_service.create(
            data.validated_data, by=request.user, request=request._request
        )
        subject = subject_service.catalogue().get(pk=subject.pk)
        return Response(s.SubjectSerializer(subject).data, status=status.HTTP_201_CREATED)


class SubjectTemplateView(SchoolViewMixin, APIView):
    permission_required = ("subjects", "create")

    @extend_schema(
        tags=TAGS["subjects"],
        summary="Add a standard subject list (GES)",
        request={"application/json": {"type": "object", "properties": {"key": {"type": "string"}}}},
    )
    def post(self, request):
        added = subject_service.apply_template(
            str(request.data.get("key", "")), by=request.user, request=request._request
        )
        return Response(
            {
                "added": added,
                "results": s.SubjectSerializer(subject_service.catalogue(), many=True).data,
            }
        )


class SubjectDetailView(SchoolViewMixin, APIView):
    permission_required = {
        "GET": ("subjects", "view"),
        "PATCH": ("subjects", "edit"),
        "DELETE": ("subjects", "delete"),
    }

    def _subject(self, subject_id):
        return _get(subject_service.catalogue(), subject_id, "We couldn’t find that subject.")

    @extend_schema(tags=TAGS["subjects"], summary="A subject", responses=s.SubjectSerializer)
    def get(self, request, subject_id):
        return Response(s.SubjectSerializer(self._subject(subject_id)).data)

    @extend_schema(
        tags=TAGS["subjects"],
        summary="Change a subject",
        request=s.SubjectUpdateSerializer,
        responses=s.SubjectSerializer,
    )
    def patch(self, request, subject_id):
        subject = _get(Subject.objects.all(), subject_id, "We couldn’t find that subject.")
        data = s.SubjectUpdateSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        subject_service.update(
            subject, data.validated_data, by=request.user, request=request._request
        )
        return Response(s.SubjectSerializer(self._subject(subject_id)).data)

    @extend_schema(tags=TAGS["subjects"], summary="Delete a subject", responses={204: None})
    def delete(self, request, subject_id):
        subject = _get(Subject.objects.all(), subject_id, "We couldn’t find that subject.")
        subject_service.delete(subject, by=request.user, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AssignmentListView(SchoolViewMixin, APIView):
    """The class–subject–teacher table. PUT saves the changed rows."""

    permission_required = {"GET": ("subjects", "view"), "PUT": ("subjects", "edit")}

    @extend_schema(
        tags=TAGS["subjects"],
        summary="Teaching assignments",
        parameters=[
            OpenApiParameter("class"),
            OpenApiParameter("subject"),
            OpenApiParameter("teacher"),
        ],
    )
    def get(self, request):
        queryset = subject_service.assignments()
        params = request.query_params
        if params.get("class"):
            queryset = queryset.filter(school_class__public_id=params["class"])
        if params.get("subject"):
            queryset = queryset.filter(subject__public_id=params["subject"])
        if params.get("teacher"):
            queryset = queryset.filter(teacher__public_id=params["teacher"])
        rows = list(queryset)
        return Response(
            {
                "results": s.AssignmentSerializer(rows, many=True).data,
                "attention": subject_service.attention(rows),
            }
        )

    @extend_schema(
        tags=TAGS["subjects"],
        summary="Save teaching assignments",
        request=s.AssignmentInputSerializer(many=True),
    )
    def put(self, request):
        data = s.AssignmentInputSerializer(data=request.data, many=True)
        data.is_valid(raise_exception=True)
        ids = [row["id"] for row in data.validated_data]
        found = {a.pk: a for a in ClassSubject.objects.filter(pk__in=ids)}
        missing = [i for i in ids if i not in found]
        if missing:
            raise NotFoundError(f"Assignment {missing[0]} doesn’t exist.")
        rows = [{**row, "assignment": found[row["id"]]} for row in data.validated_data]
        saved = subject_service.save_assignments(rows, by=request.user, request=request._request)
        return Response({"saved": saved})


# --- import -----------------------------------------------------------------------------------


class ImportTemplateView(SchoolViewMixin, APIView):
    permission_required = ("students", "create")

    @extend_schema(
        tags=TAGS["import"], summary="Download template (CSV)", responses={(200, "text/csv"): bytes}
    )
    def get(self, request):
        from django.http import HttpResponse

        body = "".join(csv_rows(imports.TEMPLATE_HEADER, [imports.TEMPLATE_EXAMPLE]))
        response = HttpResponse(body, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="students-template.csv"'
        return response


class ImportUploadView(SchoolViewMixin, APIView):
    permission_required = ("students", "create")
    parser_classes = [MultiPartParser]

    @extend_schema(
        tags=TAGS["import"],
        summary="1 · Upload file (.xlsx or .csv)",
        request={"multipart/form-data": s.ImportUploadSerializer},
    )
    def post(self, request):
        data = s.ImportUploadSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        upload = data.validated_data["file"]
        if upload.size > imports.spreadsheets.MAX_BYTES:
            raise ApiError(
                "Files can be up to 5 MB.",
                code="file_too_big",
                extra={"file": ["Files can be up to 5 MB."]},
            )
        job = imports.upload(upload.read(), upload.name, by=request.user)
        return Response(imports.summary(job), status=status.HTTP_201_CREATED)


class ImportDetailView(SchoolViewMixin, APIView):
    """2 · Match columns (PUT mapping), 3 · Review & fix (POST fixes), GET for the summary
    (and, after 4 · Import, the result)."""

    permission_required = ("students", "create")

    def _job(self, import_id):
        job = StudentImport.objects.filter(public_id=import_id).first()
        if job is None:
            raise NotFoundError("That import has expired. Upload the file again.")
        return job

    @extend_schema(tags=TAGS["import"], summary="Summary, columns and rows to fix")
    def get(self, request, import_id):
        return Response(imports.summary(self._job(import_id)))

    @extend_schema(
        tags=TAGS["import"], summary="2 · Match columns", request=s.ImportMappingSerializer
    )
    def put(self, request, import_id):
        job = self._job(import_id)
        data = s.ImportMappingSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        imports.set_mapping(job, data.validated_data["mapping"])
        return Response(imports.summary(job))

    @extend_schema(
        tags=TAGS["import"], summary="3 · Fix cells or skip rows", request=s.ImportFixesSerializer
    )
    def post(self, request, import_id):
        job = self._job(import_id)
        data = s.ImportFixesSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        if data.validated_data.get("fixes"):
            imports.fix(job, data.validated_data["fixes"])
        if data.validated_data.get("skip_rows"):
            imports.skip_rows(job, data.validated_data["skip_rows"])
        return Response(imports.summary(job))


class ImportRunView(ImportDetailView):
    @extend_schema(
        tags=TAGS["import"],
        summary="4 · Import the ready rows (runs in the "
        "background; poll the import for the result)",
        request=None,
        responses={202: None},
    )
    def post(self, request, import_id):
        job = imports.start(
            self._job(import_id), school=self.school, by=request.user, request=request._request
        )
        job.refresh_from_db()
        return Response(imports.summary(job), status=status.HTTP_202_ACCEPTED)


# --- photos -------------------------------------------------------------------------------------


def _photo_response(person):
    from django.http import HttpResponse, HttpResponseRedirect

    from .services import photos

    if not person.photo_key:
        raise NotFoundError("No photo yet.")
    link, content = photos.read(person)
    if link:
        return HttpResponseRedirect(link)
    if content is None:
        raise NotFoundError("The photo couldn’t be found.")
    response = HttpResponse(content, content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=86400"  # the ?v= in its address changes
    response["X-Content-Type-Options"] = "nosniff"
    return response


class _PhotoView(SchoolViewMixin, APIView):
    parser_classes = [MultiPartParser]
    kind = ""

    def _person(self, person_id):  # pragma: no cover - set by the subclasses
        raise NotImplementedError

    @extend_schema(summary="The photo (a JPEG)", responses={(200, "image/jpeg"): bytes})
    def get(self, request, **kwargs):
        return _photo_response(self._person(*kwargs.values()))

    @extend_schema(
        summary="Upload a photo (JPEG or PNG, up to 5 MB)",
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {"file": {"type": "string", "format": "binary"}},
            }
        },
    )
    def post(self, request, **kwargs):
        from .services import photos

        upload = request.FILES.get("file")
        if upload is None:
            raise ApiError("Choose a photo.", code="invalid", extra={"file": ["Choose a photo."]})
        person = photos.save(
            self._person(*kwargs.values()),
            upload,
            school=self.school,
            by=request.user,
            request=request._request,
        )
        return Response({"photo": photos.url(self.kind, person)})

    @extend_schema(summary="Remove the photo", responses={204: None})
    def delete(self, request, **kwargs):
        from .services import photos

        photos.remove(self._person(*kwargs.values()), by=request.user, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class StudentPhotoView(_PhotoView):
    permission_required = {
        "GET": ("students", "view"),
        "POST": ("students", "edit"),
        "DELETE": ("students", "edit"),
    }
    kind = "students"

    def _person(self, student_id):
        return _get(scope.students_for(self.account), student_id, "We couldn’t find that student.")


class StaffPhotoView(_PhotoView):
    permission_required = {
        "GET": ("staff", "view"),
        "POST": ("staff", "edit"),
        "DELETE": ("staff", "edit"),
    }
    kind = "staff"

    def _person(self, staff_id):
        return _get(_staff_queryset(self), staff_id, "We couldn’t find that staff member.")
