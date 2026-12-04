"""Lesson notes API (school addresses only): a teacher's weekly notes, the review queue and
the week overview for heads of department and admins, and the due-day setting."""

from datetime import date

from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.audit.services import record_event
from apps.core.errors import ApiError, NotFoundError
from apps.core.pagination import PagePagination
from apps.exams.serializers import ref
from apps.timetable.services import term_for

from . import serializers as s
from . import services
from .models import LessonNote, LessonNoteSettings

TAG = ["Lesson notes"]


def _query(serializer_class, data):
    found = serializer_class(data=data)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _day(value: str | None, name: str = "week") -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApiError(
            "Use a date like 2026-12-07.", code="invalid", extra={name: ["Invalid."]}
        ) from None


def _note(view, note_id) -> LessonNote:
    found = services.visible(view.account).filter(public_id=note_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that lesson note, or it isn’t yours to open.")
    return found


def _full(view, note: LessonNote) -> dict:
    fresh = services.visible(view.account).get(pk=note.pk)
    return s.note_data(fresh, view.account, full=True)


class OptionsView(SchoolViewMixin, APIView):
    """What the pages choose from: the term's weeks, what the person teaches, their role."""

    permission_required = ("lesson_notes", "view")

    @extend_schema(tags=TAG, summary="Lesson note options", parameters=[OpenApiParameter("term")])
    def get(self, request):
        term = term_for(request.query_params.get("term"))
        settings = LessonNoteSettings.current()
        today = services.monday(timezone.localdate())
        return Response(
            {
                "term": {"id": str(term.public_id), "name": term.name, "year": term.year.name},
                "terms": [
                    {"id": str(t.public_id), "name": f"{t.name} · {t.year.short_name}"}
                    for t in term.year.terms.all()
                ],
                "weeks": [
                    {**week, "due_on": services.due_date(week["starts_on"], settings)}
                    for week in services.weeks(term)
                ],
                "this_week": today,
                "teaching": [
                    {
                        "subject": ref(entry["subject"], entry["subject"].name),
                        "classes": [ref(c, c.name) for c in entry["classes"]],
                    }
                    for entry in services.teaching(self.account)
                ],
                "can_write": "create" in self.account.permission_map().get("lesson_notes", []),
                "is_reviewer": services.is_reviewer(self.account),
                "reviews_everything": services.reviews_everything(self.account),
                "settings": {
                    "due_weekday": settings.due_weekday,
                    "due_day": services.WEEKDAYS[settings.due_weekday],
                    "reminders": settings.reminders,
                },
            }
        )


class NoteListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("lesson_notes", "view"), "POST": ("lesson_notes", "create")}

    @extend_schema(
        tags=TAG,
        summary="Lesson notes",
        parameters=[
            OpenApiParameter("view", enum=["mine", "review"], description="Default: mine"),
            OpenApiParameter("status", enum=[c for c, _ in LessonNote.Status.choices]),
            OpenApiParameter("week", description="Any day of the week"),
            OpenApiParameter("subject"),
            OpenApiParameter("q"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        notes = services.visible(self.account)
        if params.get("view") == "review":
            notes = notes.exclude(teacher=self.account)
            if not services.reviews_everything(self.account):
                notes = notes.filter(subject__department__in=services.headed(self.account))
        else:
            notes = notes.filter(teacher=self.account)
        if params.get("status"):
            notes = notes.filter(status=params["status"])
        week = _day(params.get("week"))
        if week:
            notes = notes.filter(week_starting=services.monday(week))
        if params.get("subject"):
            notes = notes.filter(subject__public_id=params["subject"])
        if params.get("q"):
            q = params["q"].strip()
            notes = notes.filter(
                Q(strand__icontains=q)
                | Q(sub_strand__icontains=q)
                | Q(subject__name__icontains=q)
                | Q(teacher__user__full_name__icontains=q)
            )
        notes = notes.order_by("-week_starting", "subject__name", "created_at")
        settings = LessonNoteSettings.current()
        paginator = PagePagination()
        page = paginator.paginate_queryset(notes, request, view=self)
        return paginator.get_paginated_response(
            [s.note_data(n, self.account, settings=settings) for n in page]
        )

    @extend_schema(tags=TAG, summary="New lesson note", request=s.NoteInputSerializer)
    def post(self, request):
        values = _query(s.NoteInputSerializer, request.data)
        term = services.term_of(services.monday(values["week_starting"]))
        if term is None:
            raise ApiError(
                "That week isn’t in a term.",
                code="invalid",
                extra={"week_starting": ["Choose a week in a term."]},
            )
        note = services.create(self.account, term, values, request=request._request)
        return Response(_full(self, note), status=status.HTTP_201_CREATED)


class NoteDetailView(SchoolViewMixin, APIView):
    permission_required = {
        "GET": ("lesson_notes", "view"),
        "PATCH": ("lesson_notes", "edit"),
        "DELETE": ("lesson_notes", "delete"),
    }

    @extend_schema(tags=TAG, summary="A lesson note")
    def get(self, request, note_id):
        return Response(_full(self, _note(self, note_id)))

    @extend_schema(tags=TAG, summary="Change a lesson note", request=s.NoteUpdateSerializer)
    def patch(self, request, note_id):
        note = _note(self, note_id)
        values = _query(s.NoteUpdateSerializer, request.data)
        services.update(self.account, note, values, request=request._request)
        return Response(_full(self, note))

    @extend_schema(tags=TAG, summary="Delete a draft")
    def delete(self, request, note_id):
        services.delete(self.account, _note(self, note_id), request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class SubmitView(SchoolViewMixin, APIView):
    permission_required = ("lesson_notes", "edit")

    @extend_schema(tags=TAG, summary="Submit for review", request=None)
    def post(self, request, note_id):
        note = _note(self, note_id)
        services.submit(self.account, note, school=self.school, request=request._request)
        return Response(_full(self, note))


class ApproveView(SchoolViewMixin, APIView):
    permission_required = ("lesson_notes", "view")

    @extend_schema(tags=TAG, summary="Approve", request=s.ReviewSerializer)
    def post(self, request, note_id):
        note = _note(self, note_id)
        values = _query(s.ReviewSerializer, request.data)
        services.approve(
            self.account,
            note,
            values.get("comment", ""),
            school=self.school,
            request=request._request,
        )
        return Response(_full(self, note))


class ReturnView(SchoolViewMixin, APIView):
    permission_required = ("lesson_notes", "view")

    @extend_schema(tags=TAG, summary="Send back with a comment", request=s.ReviewSerializer)
    def post(self, request, note_id):
        note = _note(self, note_id)
        values = _query(s.ReviewSerializer, request.data)
        services.send_back(
            self.account,
            note,
            values.get("comment", ""),
            school=self.school,
            request=request._request,
        )
        return Response(_full(self, note))


class CopyView(SchoolViewMixin, APIView):
    permission_required = ("lesson_notes", "create")

    @extend_schema(tags=TAG, summary="Copy to another week (a new draft)", request=s.CopySerializer)
    def post(self, request, note_id):
        note = _note(self, note_id)
        values = _query(s.CopySerializer, request.data)
        made = services.copy(self.account, note, values["week_starting"], request=request._request)
        return Response(_full(self, made), status=status.HTTP_201_CREATED)


class OverviewView(SchoolViewMixin, APIView):
    """For reviewers: every teacher–subject they look after, and that week's note."""

    permission_required = ("lesson_notes", "view")

    @extend_schema(
        tags=TAG, summary="Week overview", parameters=[OpenApiParameter("week", required=True)]
    )
    def get(self, request):
        if not services.is_reviewer(self.account):
            raise ApiError(
                "Heads of department and admins see the week overview.",
                code="permission_denied",
                status=403,
            )
        week = services.monday(_day(request.query_params.get("week")) or timezone.localdate())
        term = services.term_of(week)
        settings = LessonNoteSettings.current()
        rows = services.overview(self.account, week)
        counts = {"approved": 0, "submitted": 0, "returned": 0, "missing": 0}
        results = []
        for row in rows:
            note = row.note if row.note and row.note.status != LessonNote.Status.DRAFT else None
            state = note.status if note else "missing"
            counts[state] += 1
            results.append(
                {
                    "teacher": {
                        "id": str(row.teacher.public_id),
                        "full_name": row.teacher.full_name,
                    },
                    "subject": ref(row.subject, row.subject.name),
                    "classes": [ref(c, c.name) for c in row.classes],
                    "status": state,
                    "late": bool(note and note.submitted_late),
                    "note": str(note.public_id) if note else None,
                }
            )
        return Response(
            {
                "week": s.week_data(term, week) if term else None,
                "due_on": services.due_date(week, settings),
                "is_break": bool(term and services.in_break(term, week)),
                "counts": counts,
                "results": results,
            }
        )


class SettingsView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("lesson_notes", "view"), "PUT": ("settings", "edit")}

    def _data(self, settings):
        return {
            "due_weekday": settings.due_weekday,
            "due_day": services.WEEKDAYS[settings.due_weekday],
            "reminders": settings.reminders,
        }

    @extend_schema(tags=TAG, summary="When notes are due")
    def get(self, request):
        return Response(self._data(LessonNoteSettings.current()))

    @extend_schema(tags=TAG, summary="Change when notes are due", request=s.SettingsSerializer)
    def put(self, request):
        values = _query(s.SettingsSerializer, request.data)
        settings = LessonNoteSettings.current()
        settings.due_weekday = values["due_weekday"]
        settings.reminders = values["reminders"]
        settings.save()
        record_event(
            "lesson_notes.settings_saved",
            actor=request.user,
            target=settings,
            summary=f"Due {services.WEEKDAYS[settings.due_weekday]}"
            + ("" if settings.reminders else " · no reminders"),
            request=request._request,
        )
        return Response(self._data(settings))
