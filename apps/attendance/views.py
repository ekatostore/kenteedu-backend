"""Attendance API (school addresses only): take attendance (06/05), history, today's registers
(teacher dashboard), reports (06/13), per-student and per-class figures, settings."""

from django.db.models import Count, Q
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.academics.models import SchoolClass
from apps.access import permissions as catalogue
from apps.access.authentication import SchoolViewMixin
from apps.audit.services import record_event
from apps.core.csvexport import csv_rows
from apps.core.errors import ApiError, NotFoundError
from apps.people.services import scope
from apps.timetable.services import term_for

from . import rules, services
from . import serializers as s
from .models import AttendanceSettings, Register

TAG = ["School · attendance"]


def _query(serializer_class, params):
    data = serializer_class(data=params)
    data.is_valid(raise_exception=True)
    return data.validated_data


def _own_class(view, school_class) -> SchoolClass:
    """Only the class's class teacher (or whole-school staff) can open its registers."""
    if not services.classes_for(view.account).filter(pk=school_class.pk).exists():
        if school_class.pk in scope.class_ids_for(view.account):  # they teach a subject there
            lead = school_class.class_teacher
            raise ApiError(
                f"Only {school_class.name}’s class teacher"
                + (f", {lead.user.full_name}," if lead else "")
                + " takes its registers and sees its attendance.",
                code="not_class_teacher",
                status=403,
            )
        raise NotFoundError("We couldn’t find that class.")
    return school_class


class SettingsView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("attendance", "view"), "PUT": ("settings", "edit")}

    @extend_schema(tags=TAG, summary="Attendance settings", responses=s.SettingsSerializer)
    def get(self, request):
        return Response(s.SettingsSerializer(AttendanceSettings.load()).data)

    @extend_schema(
        tags=TAG,
        summary="Change attendance settings",
        request=s.SettingsSerializer,
        responses=s.SettingsSerializer,
    )
    def put(self, request):
        data = s.SettingsSerializer(AttendanceSettings.load(), data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        record = services.save_settings(
            data.validated_data, by=request.user, request=request._request
        )
        return Response(s.SettingsSerializer(record).data)


class ClassListView(SchoolViewMixin, APIView):
    """The classes this person takes registers for (the Class picker)."""

    permission_required = ("attendance", "view")

    @extend_schema(tags=TAG, summary="Classes I can take attendance for")
    def get(self, request):
        settings_ = AttendanceSettings.load()
        return Response(
            {
                "sessions": [
                    {"key": k, "label": rules.SESSIONS[k]} for k in settings_.session_keys
                ],
                "sms_absent_default": settings_.sms_absent_default,
                "results": [
                    {
                        "id": str(c.public_id),
                        "name": c.name,
                        "is_class_teacher": c.class_teacher_id == self.account.pk,
                        "class_teacher": c.class_teacher.user.full_name
                        if c.class_teacher
                        else None,
                    }
                    for c in services.classes_for(self.account)
                ],
            }
        )


class RegisterView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("attendance", "view"), "PUT": ("attendance", "create")}

    @extend_schema(
        tags=TAG,
        summary="A register (06/05)",
        parameters=[
            OpenApiParameter("school_class", required=True),
            OpenApiParameter("date", required=True),
            OpenApiParameter("session", enum=list(rules.SESSIONS)),
        ],
    )
    def get(self, request):
        values = _query(s.SheetQuerySerializer, request.query_params)
        school_class = _own_class(self, values["school_class"])
        sheet = services.sheet(school_class, values["date"], values["session"])
        data = s.sheet_data(school_class, values["date"], values["session"], sheet)
        settings_ = AttendanceSettings.load()
        data["send_sms_default"] = settings_.sms_absent_default
        term = services.term_on(values["date"])
        data["problem"] = rules.date_problem(
            values["date"],
            today=timezone.localdate(),
            term=services.term_dates(term),
            school_days=services.school_days(),
        )
        return Response(data)

    @extend_schema(
        tags=TAG, summary="Save draft / Submit register", request=s.SaveRegisterSerializer
    )
    def put(self, request):
        values = _query(s.SaveRegisterSerializer, request.data)
        school_class = _own_class(self, values["school_class"])
        existing = services.find(school_class, values["date"], values["session"])
        syncing = "base_updated_at" in values and not values["force"]
        if (
            existing is not None
            and existing.status == Register.Status.SUBMITTED
            and not (
                catalogue.allows(
                    self.account.permission_map(), "attendance", "edit", self.school.enabled_modules
                )
            )
        ):
            # A resend from a phone that lost the answer: already there, nothing to change.
            if not (syncing and services.same_marks(existing, values["marks"])):
                raise ApiError(
                    "You can’t change a submitted register.", code="permission_denied", status=403
                )
            sheet = services.sheet(school_class, values["date"], values["session"])
            data = s.sheet_data(school_class, values["date"], values["session"], sheet)
            data["sms_queued"] = 0
            data["unchanged"] = True
            return Response(data)
        send_sms = values.get("send_sms")
        if send_sms is None:
            send_sms = AttendanceSettings.load().sms_absent_default
        result = services.save(
            self.school,
            school_class,
            values["date"],
            values["session"],
            values["marks"],
            submit=values["submit"],
            send_sms=send_sms,
            account=self.account,
            request=request._request,
            base=values["base_updated_at"] if syncing else services.UNCHECKED,
            offline=values["offline"],
        )
        sheet = services.sheet(school_class, values["date"], values["session"])
        data = s.sheet_data(school_class, values["date"], values["session"], sheet)
        data["sms_queued"] = result["sms_queued"]
        data["unchanged"] = result.get("unchanged", False)
        return Response(data)


class MarkAllPresentView(SchoolViewMixin, APIView):
    permission_required = ("attendance", "create")

    @extend_schema(
        tags=TAG,
        summary="Mark all present (unmarked students, as a draft)",
        request=s.SheetQuerySerializer,
    )
    def post(self, request):
        values = _query(s.SheetQuerySerializer, request.data)
        school_class = _own_class(self, values["school_class"])
        services.mark_all_present(
            school_class, values["date"], values["session"], account=self.account
        )
        sheet = services.sheet(school_class, values["date"], values["session"])
        return Response(s.sheet_data(school_class, values["date"], values["session"], sheet))


class HistoryView(SchoolViewMixin, APIView):
    permission_required = ("attendance", "view")

    @extend_schema(
        tags=TAG,
        summary="A class's registers (History)",
        parameters=[
            OpenApiParameter("school_class", required=True),
            OpenApiParameter("start"),
            OpenApiParameter("end"),
        ],
    )
    def get(self, request):
        values = _query(s.HistoryQuerySerializer, request.query_params)
        school_class = _own_class(self, values["school_class"])
        registers = (
            Register.objects.filter(school_class=school_class)
            .annotate(
                **{
                    status: Count("marks", filter=Q(marks__status=status))
                    for status in rules.STATUSES
                }
            )
            .select_related("taken_by")
        )
        if values.get("start"):
            registers = registers.filter(date__gte=values["start"])
        if values.get("end"):
            registers = registers.filter(date__lte=values["end"])
        return Response(
            {
                "results": [
                    {
                        "id": str(r.public_id),
                        "date": r.date,
                        "session": r.session,
                        "status": r.status,
                        "taken_by": r.taken_by.full_name if r.taken_by else None,
                        "submitted_at": r.submitted_at,
                        "counts": {k: getattr(r, k) for k in rules.STATUSES},
                        "rate": rules.rate({k: getattr(r, k) for k in rules.STATUSES}),
                    }
                    for r in registers[:200]
                ]
            }
        )


class TodayView(SchoolViewMixin, APIView):
    permission_required = ("attendance", "view")

    @extend_schema(tags=TAG, summary="Today's registers for my classes (teacher dashboard)")
    def get(self, request):
        return Response(services.due_today(self.account))


def _report(view, params):
    values = _query(s.ReportQuerySerializer, params)
    term = term_for(values.get("term"))
    if values.get("school_class") is not None:
        _own_class(view, values["school_class"])
    return services.report(
        view.account,
        term,
        period=values["period"],
        level=values.get("level"),
        school_class=values.get("school_class"),
        start=values.get("start"),
        end=values.get("end"),
    )


REPORT_PARAMS = [
    OpenApiParameter("term"),
    OpenApiParameter("period", enum=list(services.PERIODS)),
    OpenApiParameter("level"),
    OpenApiParameter("school_class"),
    OpenApiParameter("start"),
    OpenApiParameter("end"),
]


class ReportView(SchoolViewMixin, APIView):
    permission_required = ("attendance", "view")

    @extend_schema(tags=TAG, summary="Attendance reports (06/13)", parameters=REPORT_PARAMS)
    def get(self, request):
        return Response(_report(self, request.query_params))


class ReportExportView(SchoolViewMixin, APIView):
    permission_required = ("attendance", "export")

    @extend_schema(
        tags=TAG,
        summary="Export: every student's attendance (CSV)",
        parameters=REPORT_PARAMS,
        responses={(200, "text/csv"): bytes},
    )
    def get(self, request):
        values = _query(s.ReportQuerySerializer, request.query_params)
        term = term_for(values.get("term"))
        start, end = services.period_dates(
            values["period"], term, start=values.get("start"), end=values.get("end")
        )
        classes = services.classes_for(self.account)
        if values.get("level") is not None:
            classes = classes.filter(level=values["level"])
        if values.get("school_class") is not None:
            classes = classes.filter(pk=values["school_class"].pk)
        settings_ = AttendanceSettings.load()
        rows = []
        for school_class in classes:
            marks = services.submitted_marks(term, start=start, end=end).filter(
                register__school_class=school_class
            )
            rates = services.rates_by_student(marks)
            for student in services.roster(school_class, min(end, term.ends_on)):
                figures = rates.get(
                    student.pk, {"counts": {k: 0 for k in rules.STATUSES}, "rate": None}
                )
                counts = figures["counts"]
                rows.append(
                    [
                        student.admission_number,
                        student.short_name,
                        school_class.name,
                        counts["present"],
                        counts["late"],
                        counts["absent"],
                        counts["excused"],
                        rules.days_lost(counts["absent"], settings_.registers_per_day),
                        "" if figures["rate"] is None else f"{figures['rate']}%",
                    ]
                )
        record_event(
            "attendance.exported",
            actor=request.user,
            summary=f"{len(rows)} students · {start:%d %b} – {end:%d %b %Y}",
            request=request._request,
        )
        header = [
            "Admission number",
            "Student",
            "Class",
            "Present",
            "Late",
            "Absent",
            "Excused",
            "Days absent",
            "Attendance",
        ]
        response = HttpResponse(
            "".join(csv_rows(header, rows)), content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = (
            f'attachment; filename="attendance-{start:%Y%m%d}-{end:%Y%m%d}.csv"'
        )
        return response


class StudentAttendanceView(SchoolViewMixin, APIView):
    """Student profile → Attendance; the parent dashboard."""

    permission_required = ("attendance", "view")

    @extend_schema(
        tags=TAG, summary="A student's attendance this term", parameters=[OpenApiParameter("term")]
    )
    def get(self, request, student_id):
        student = scope.students_for(self.account).filter(public_id=student_id).first()
        # A subject teacher sees the student, but attendance is the class teacher's.
        if student is None or not scope.leads_student(self.account, student):
            raise NotFoundError("We couldn’t find that student.")
        term = term_for(request.query_params.get("term"))
        return Response(services.student_summary(student, term))


class ClassAttendanceView(SchoolViewMixin, APIView):
    """Class detail: the attendance figure and column."""

    permission_required = ("attendance", "view")

    @extend_schema(
        tags=TAG, summary="A class's attendance this term", parameters=[OpenApiParameter("term")]
    )
    def get(self, request, class_id):
        school_class = (
            SchoolClass.objects.select_related("level").filter(public_id=class_id).first()
        )
        if school_class is None:
            raise NotFoundError("We couldn’t find that class.")
        _own_class(self, school_class)
        term = term_for(request.query_params.get("term"))
        students = services.class_students(school_class, term)
        counts = dict(
            services.submitted_marks(term)
            .filter(register__school_class=school_class)
            .values_list("status")
            .annotate(n=Count("id"))
        )
        return Response(
            {
                "school_class": {"id": str(school_class.public_id), "name": school_class.name},
                "term": {"id": str(term.public_id), "name": term.name},
                "rate": rules.rate(counts),
                "students": students,
            }
        )
