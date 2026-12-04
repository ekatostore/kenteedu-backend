"""Timetable API (school addresses only): the school day, the builder (06/04), class and
teacher views, and today's lessons (teacher dashboard)."""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.academics.models import ClassSubject, SchoolClass
from apps.access import permissions as catalogue
from apps.access.authentication import SchoolViewMixin
from apps.core.errors import ApiError, NotFoundError
from apps.people.models import Staff
from apps.people.services import scope

from . import rules, services
from . import serializers as s
from .models import Lesson, Timetable

TAG = ["School · timetable"]
VIEW = ("timetable", "view")
EDIT = ("timetable", "edit")
TERM = OpenApiParameter("term", description="Term id (default: the current term)")


def _can_edit(view) -> bool:
    return catalogue.allows(
        view.account.permission_map(), "timetable", "edit", view.school.enabled_modules
    )


def _class_for(view, class_id) -> SchoolClass:
    """Parents and students only see their own children's classes."""
    queryset = SchoolClass.objects.select_related("level")
    if view.account.role.data_scope in {"own_children", "self"}:
        visible = scope.students_for(view.account).values_list(
            "enrollments__school_class", flat=True
        )
        queryset = queryset.filter(pk__in=visible)
    elif view.account.role.data_scope == "own_classes":  # teachers: classes they lead or teach
        queryset = queryset.filter(pk__in=scope.class_ids_for(view.account))
    found = queryset.filter(public_id=class_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that class.")
    return found


def _grid(view, school_class, term, timetable, *, editing: bool) -> dict:
    day, periods = services.school_day()
    data = {
        "school_class": {
            "id": str(school_class.public_id),
            "name": school_class.name,
            "room": school_class.room,
        },
        "term": {"id": str(term.public_id), "name": term.name, "year": term.year.short_name},
        **s.school_day_data(day, periods),
        "timetable": s.timetable_data(timetable),
        "lessons": [s.lesson_data(x) for x in timetable.lessons.all()] if timetable else [],
        "can_edit": editing,
    }
    if editing and timetable is not None:
        data["problems"] = services.problems(timetable)
    elif editing and timetable is None:
        data["problems"] = {
            "conflicts": [],
            "unscheduled": [
                {
                    "assignment": a.pk,
                    "subject": a.subject.name,
                    "code": a.subject.code,
                    "teacher": a.teacher.full_name if a.teacher else None,
                    "count": a.periods_per_week,
                }
                for a in services.needs(school_class)
                if a.periods_per_week
            ],
        }
    return data


class SchoolDayView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PUT": EDIT}

    @extend_schema(tags=TAG, summary="The school day: days and periods")
    def get(self, request):
        return Response(s.school_day_data(*services.school_day()))

    @extend_schema(tags=TAG, summary="Change the school day", request=s.SchoolDayInputSerializer)
    def put(self, request):
        data = s.SchoolDayInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        result = services.save_school_day(
            values["days"],
            values["periods"],
            confirm=values["confirm"],
            by=request.user,
            request=request._request,
        )
        return Response(s.school_day_data(*result))


class OverviewView(SchoolViewMixin, APIView):
    """Every class with its timetable status, for the class picker."""

    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Classes and their timetable status", parameters=[TERM])
    def get(self, request):
        term = services.term_for(request.query_params.get("term"))
        rows = {}
        for timetable in Timetable.objects.filter(term=term, status__in=services.LIVE):
            entry = rows.setdefault(timetable.school_class_id, {})
            entry[timetable.status] = timetable.version
        classes = SchoolClass.objects.select_related("level")
        if self.account.role.data_scope in {"own_children", "self"}:
            classes = classes.filter(
                pk__in=scope.students_for(self.account).values_list(
                    "enrollments__school_class", flat=True
                )
            )
        elif self.account.role.data_scope == "own_classes":
            classes = classes.filter(pk__in=scope.class_ids_for(self.account))
        return Response(
            {
                "term": {"id": str(term.public_id), "name": term.name},
                "results": [
                    {
                        "id": str(c.public_id),
                        "name": c.name,
                        "published_version": rows.get(c.pk, {}).get("published"),
                        "draft_version": rows.get(c.pk, {}).get("draft"),
                    }
                    for c in classes
                ],
            }
        )


class ClassTimetableView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(
        tags=TAG,
        summary="A class's week",
        parameters=[
            TERM,
            OpenApiParameter(
                "version",
                enum=["published", "current"],
                description="current = the draft being edited (editors only)",
            ),
        ],
    )
    def get(self, request, class_id):
        school_class = _class_for(self, class_id)
        term = services.term_for(request.query_params.get("term"))
        editing = _can_edit(self) and request.query_params.get("version") == "current"
        timetable = (
            services.current(school_class, term)
            if editing
            else services.published(school_class, term)
        )
        return Response(_grid(self, school_class, term, timetable, editing=editing))


class _BuilderView(SchoolViewMixin, APIView):
    permission_required = EDIT

    def _context(self, class_id):
        school_class = _class_for(self, class_id)
        term = services.term_for(
            self.request.query_params.get("term") or self.request.data.get("term")
        )
        return school_class, term

    def _respond(self, school_class, term, code=status.HTTP_200_OK):
        timetable = services.current(school_class, term)
        return Response(_grid(self, school_class, term, timetable, editing=True), status=code)


class EditView(_BuilderView):
    @extend_schema(tags=TAG, summary="Start editing (a draft: the next version)", request=None)
    def post(self, request, class_id):
        school_class, term = self._context(class_id)
        services.draft_for(school_class, term, by=request.user)
        return self._respond(school_class, term)


class LessonListView(_BuilderView):
    @extend_schema(tags=TAG, summary="Place a lesson", request=s.LessonInputSerializer)
    def post(self, request, class_id):
        school_class, term = self._context(class_id)
        data = s.LessonInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        assignment = (
            ClassSubject.objects.select_related("subject", "teacher")
            .filter(pk=values["assignment"], school_class=school_class)
            .first()
        )
        if assignment is None:
            raise ApiError("That subject isn’t taught in this class.", code="wrong_class")
        draft = services.draft_for(school_class, term, by=request.user)
        services.place(
            draft,
            day=values["day"],
            period=values["period"],
            assignment=assignment,
            room=values["room"],
            by=request.user,
        )
        return self._respond(school_class, term, status.HTTP_201_CREATED)


class LessonDetailView(SchoolViewMixin, APIView):
    permission_required = EDIT

    def _lesson(self, lesson_id) -> Lesson:
        lesson = (
            Lesson.objects.select_related(
                "timetable__school_class__level",
                "timetable__term__year",
                "period",
                "assignment__subject",
                "assignment__teacher",
            )
            .filter(pk=lesson_id)
            .first()
        )
        if lesson is None:
            raise NotFoundError("That lesson isn’t on the timetable any more.")
        return lesson

    def _respond(self, timetable):
        timetable = services.current(timetable.school_class, timetable.term)
        return Response(
            _grid(self, timetable.school_class, timetable.term, timetable, editing=True)
        )

    @extend_schema(
        tags=TAG, summary="Move a lesson (onto another: they swap)", request=s.LessonMoveSerializer
    )
    def patch(self, request, lesson_id):
        lesson = self._lesson(lesson_id)
        data = s.LessonMoveSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        services.move(lesson, day=values["day"], period=values["period"], room=values.get("room"))
        return self._respond(lesson.timetable)

    @extend_schema(tags=TAG, summary="Take a lesson off the timetable")
    def delete(self, request, lesson_id):
        lesson = self._lesson(lesson_id)
        services.remove(lesson)
        return self._respond(lesson.timetable)


class _DraftActionView(_BuilderView):
    def _draft(self, class_id):
        school_class, term = self._context(class_id)
        draft = (
            Timetable.objects.select_related("school_class__level", "term")
            .filter(school_class=school_class, term=term, status=Timetable.Status.DRAFT)
            .first()
        )
        if draft is None:
            raise ApiError("There’s no draft to work on. Start editing first.", code="no_draft")
        return school_class, term, draft


class AutoFillView(_DraftActionView):
    @extend_schema(tags=TAG, summary="Auto-fill the free slots", request=None)
    def post(self, request, class_id):
        school_class, term = self._context(class_id)
        draft = services.draft_for(school_class, term, by=request.user)
        result = services.auto_fill(draft, by=request.user, request=request._request)
        response = self._respond(school_class, term)
        response.data["auto_fill"] = result
        return response


class ClearView(_DraftActionView):
    @extend_schema(tags=TAG, summary="Take every lesson off the draft", request=None)
    def post(self, request, class_id):
        school_class, term, draft = self._draft(class_id)
        services.clear(draft)
        return self._respond(school_class, term)


class PublishView(_DraftActionView):
    @extend_schema(tags=TAG, summary="Publish timetable", request=None)
    def post(self, request, class_id):
        school_class, term, draft = self._draft(class_id)
        services.publish(draft, by=request.user, request=request._request)
        return self._respond(school_class, term)


class DiscardView(_DraftActionView):
    @extend_schema(
        tags=TAG, summary="Discard the draft (the published version stays)", request=None
    )
    def post(self, request, class_id):
        school_class, term, draft = self._draft(class_id)
        services.discard(draft, by=request.user, request=request._request)
        return self._respond(school_class, term)


class TeacherTimetableView(SchoolViewMixin, APIView):
    """Teacher view: a teacher's week across classes."""

    permission_required = VIEW

    @extend_schema(
        tags=TAG,
        summary="A teacher's week",
        parameters=[TERM, OpenApiParameter("version", enum=["published", "current"])],
    )
    def get(self, request, staff_id):
        if self.account.role.data_scope in {"own_children", "self"}:
            raise NotFoundError("We couldn’t find that teacher.")
        staff = Staff.objects.filter(public_id=staff_id).first()
        if staff is None:
            raise NotFoundError("We couldn’t find that teacher.")
        term = services.term_for(request.query_params.get("term"))
        drafts = _can_edit(self) and request.query_params.get("version") == "current"
        lessons = services.teacher_lessons(staff, term, include_drafts=drafts)
        day, periods = services.school_day()
        return Response(
            {
                "teacher": {"id": str(staff.public_id), "full_name": staff.full_name},
                "term": {"id": str(term.public_id), "name": term.name},
                **s.school_day_data(day, periods),
                "lessons": [s.lesson_data(x, with_class=True) for x in lessons],
                "periods_per_week": len(lessons),
            }
        )


class TodayView(SchoolViewMixin, APIView):
    """Today's lessons for the signed-in teacher (teacher dashboard)."""

    permission_required = None

    @extend_schema(tags=TAG, summary="My lessons today")
    def get(self, request):
        staff = Staff.objects.filter(account=self.account).first()
        if staff is None:
            return Response({"date": None, "lessons": []})
        data = services.today(staff)
        data["day"] = rules.DAY_NAMES[data["date"].weekday()] if data["date"] else None
        return Response(data)


# --- printing (G2) -------------------------------------------------------------------------------


def _school_look() -> tuple[str, str]:
    from apps.school.models import SchoolProfile

    profile = SchoolProfile.objects.filter(pk=1).first()
    name = profile.name if profile else ""
    return name, (profile.primary_colour if profile else "") or "#123B2A"


def _class_week(school_class, term):
    from .pdf import Week

    timetable = services.published(school_class, term)
    teacher = school_class.class_teacher.user.full_name if school_class.class_teacher else ""
    return Week(
        title=school_class.name,
        subtitle=f"Class teacher: {teacher}" if teacher else "Published timetable",
        lessons=list(timetable.lessons.all()) if timetable else [],
        show="teacher",
    )


def _teacher_week(staff, term):
    from .pdf import Week

    lessons = list(services.teacher_lessons(staff, term))
    count = len(lessons)
    return Week(
        title=" ".join(p for p in (staff.title, staff.full_name) if p),
        subtitle=f"{count} lesson{'s' if count != 1 else ''} a week",
        lessons=lessons,
        show="class",
    )


class PdfView(SchoolViewMixin, APIView):
    """?class=<id> or ?teacher=<id> for one week; ?all=classes or ?all=teachers for every one
    (whole-school staff: one per page)."""

    permission_required = VIEW

    @extend_schema(
        tags=TAG,
        summary="Print timetables (PDF)",
        parameters=[
            TERM,
            OpenApiParameter("class"),
            OpenApiParameter("teacher"),
            OpenApiParameter("all", enum=["classes", "teachers"]),
        ],
        responses={(200, "application/pdf"): bytes},
    )
    def get(self, request):
        from django.http import HttpResponse

        from apps.campuses.services import limit_classes, limit_staff

        from .pdf import render

        params = request.query_params
        term = services.term_for(params.get("term"))
        whole = self.account.role.data_scope == "all" or self.account.role.is_system
        if params.get("class"):
            weeks = [_class_week(_class_for(self, params["class"]), term)]
            name = weeks[0].title
        elif params.get("teacher"):
            if self.account.role.data_scope in {"own_children", "self"}:
                raise NotFoundError("We couldn’t find that teacher.")
            staff = Staff.objects.filter(public_id=params["teacher"]).first()
            if staff is None:
                raise NotFoundError("We couldn’t find that teacher.")
            weeks = [_teacher_week(staff, term)]
            name = staff.full_name
        elif params.get("all") in {"classes", "teachers"}:
            if not whole:
                raise ApiError(
                    "Printing every timetable is for staff who see the whole school.",
                    code="permission_denied",
                    status=403,
                )
            if params["all"] == "classes":
                classes = limit_classes(
                    self.account,
                    SchoolClass.objects.select_related("level", "class_teacher__user").filter(
                        level__deleted_at__isnull=True
                    ),
                )
                weeks = [
                    _class_week(c, term) for c in classes.order_by("level__position", "section")
                ]
            else:
                teachers = limit_staff(
                    self.account,
                    Staff.objects.filter(
                        assignments__lessons__timetable__term=term,
                        assignments__lessons__timetable__status=Timetable.Status.PUBLISHED,
                    ).distinct(),
                ).order_by("last_name", "first_name")
                weeks = [_teacher_week(t, term) for t in teachers]
            name = f"all-{params['all']}"
        else:
            raise ApiError("Say which timetable: class, teacher or all.", code="invalid")
        school, primary = _school_look()
        content = render(
            weeks,
            school_name=school,
            primary=primary,
            term_label=f"{term.year.short_name or term.year.name}, {term.name}",
        )
        slug = "".join(ch if ch.isalnum() else "-" for ch in name.lower()).strip("-")
        response = HttpResponse(content, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="timetable-{slug}.pdf"'
        return response
