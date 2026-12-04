"""Academic structure API (school addresses only): years & terms, grading scales, grade
levels & classes, departments (screens 06/01, 06/02, 06/10, 06/15 and wizard steps 2 and 4)."""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.access.models import SchoolAccount
from apps.core.errors import ApiError, NotFoundError
from apps.school.models import SetupProgress

from . import serializers as s
from . import templates
from .models import AcademicYear, Department, GradeLevel, GradingScale, SchoolClass
from .services import grading, structure, years

TAG = ["School · academics"]
SETUP_VIEW = ("academic_setup", "view")
SETUP_EDIT = ("academic_setup", "edit")


def _get(model, public_id, message: str, queryset=None):
    found = (queryset if queryset is not None else model.objects).filter(public_id=public_id)
    found = found.first()
    if found is None:
        raise NotFoundError(message)
    return found


# --- years and terms ---------------------------------------------------------------------------


class YearListView(SchoolViewMixin, APIView):
    permission_required = {"GET": SETUP_VIEW, "POST": SETUP_EDIT}

    @extend_schema(
        tags=TAG, summary="Academic years (screen 06/01)", responses=s.YearSerializer(many=True)
    )
    def get(self, request):
        queryset = AcademicYear.objects.prefetch_related("terms")
        return Response(s.YearSerializer(queryset, many=True).data)

    @extend_schema(
        tags=TAG,
        summary="New academic year with its terms",
        request=s.YearInputSerializer,
        responses={201: s.YearSerializer},
    )
    def post(self, request):
        data = s.YearInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        year = years.save_year(data.validated_data, by=request.user, request=request._request)
        return Response(s.YearSerializer(year).data, status=status.HTTP_201_CREATED)


class YearDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": SETUP_VIEW, "PUT": SETUP_EDIT}

    @extend_schema(tags=TAG, summary="One academic year", responses=s.YearSerializer)
    def get(self, request, year_id):
        return Response(
            s.YearSerializer(_get(AcademicYear, year_id, "That year doesn’t exist.")).data
        )

    @extend_schema(
        tags=TAG,
        summary="Change a year and its terms",
        request=s.YearInputSerializer,
        responses=s.YearSerializer,
    )
    def put(self, request, year_id):
        year = _get(AcademicYear, year_id, "That year doesn’t exist.")
        data = s.YearInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        year = years.save_year(
            data.validated_data, year=year, by=request.user, request=request._request
        )
        return Response(s.YearSerializer(year).data)


class MakeCurrentView(SchoolViewMixin, APIView):
    permission_required = SETUP_EDIT

    @extend_schema(
        tags=TAG, summary="Make this the current year", request=None, responses=s.YearSerializer
    )
    def post(self, request, year_id):
        year = _get(AcademicYear, year_id, "That year doesn’t exist.")
        if year.status == AcademicYear.Status.ARCHIVED:
            raise ApiError("An archived year can’t become current.", code="year_archived")
        years.make_current(year)
        return Response(s.YearSerializer(year).data)


class CalendarView(SchoolViewMixin, APIView):
    @extend_schema(tags=TAG, summary="Current year, term and week (the header)")
    def get(self, request):
        return Response(years.calendar())


# --- grading scales ----------------------------------------------------------------------------


class PresetListView(SchoolViewMixin, APIView):
    permission_required = SETUP_VIEW

    @extend_schema(tags=TAG, summary="Grading presets (GES Basic, KG descriptive, WAEC)")
    def get(self, request):
        return Response(
            {
                "presets": [grading.preset(key) for key in templates.GRADING_TEMPLATES],
                "rounding": [{"key": k, "label": v} for k, v in templates.ROUNDING.items()],
            }
        )


def _scales():
    return GradingScale.objects.prefetch_related("bands", "levels")


class ScaleListView(SchoolViewMixin, APIView):
    permission_required = {"GET": SETUP_VIEW, "POST": SETUP_EDIT}

    @extend_schema(
        tags=TAG, summary="Grading scales (screen 06/15)", responses=s.ScaleSerializer(many=True)
    )
    def get(self, request):
        return Response(s.ScaleSerializer(_scales(), many=True).data)

    @extend_schema(
        tags=TAG,
        summary="New scale",
        request=s.ScaleInputSerializer,
        responses={201: s.ScaleSerializer},
    )
    def post(self, request):
        data = s.ScaleInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        scale = grading.save_scale(data.validated_data, by=request.user, request=request._request)
        return Response(
            s.ScaleSerializer(_scales().get(pk=scale.pk)).data, status=status.HTTP_201_CREATED
        )


class ScaleDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": SETUP_VIEW, "PUT": SETUP_EDIT, "DELETE": SETUP_EDIT}

    @extend_schema(tags=TAG, summary="One scale", responses=s.ScaleSerializer)
    def get(self, request, scale_id):
        return Response(
            s.ScaleSerializer(
                _get(GradingScale, scale_id, "That scale doesn’t exist.", _scales())
            ).data
        )

    @extend_schema(
        tags=TAG,
        summary="Save a scale",
        request=s.ScaleInputSerializer,
        responses=s.ScaleSerializer,
    )
    def put(self, request, scale_id):
        scale = _get(GradingScale, scale_id, "That scale doesn’t exist.")
        data = s.ScaleInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        grading.save_scale(
            data.validated_data, scale=scale, by=request.user, request=request._request
        )
        return Response(s.ScaleSerializer(_scales().get(pk=scale.pk)).data)

    @extend_schema(tags=TAG, summary="Delete a scale", responses={204: None})
    def delete(self, request, scale_id):
        grading.delete_scale(
            _get(GradingScale, scale_id, "That scale doesn’t exist."),
            by=request.user,
            request=request._request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- grade levels and classes ------------------------------------------------------------------


class LevelListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("classes", "view"), "POST": ("classes", "create")}

    @extend_schema(
        tags=TAG,
        summary="Grade levels with their classes (wizard step 4)",
        responses=s.LevelSerializer(many=True),
    )
    def get(self, request):
        levels = s.LevelSerializer(structure.levels_with_classes(), many=True).data
        own = _own_ids(self)
        if own is not None:  # a teacher: only the levels and classes they lead or teach in
            mine = {
                str(p)
                for p in SchoolClass.objects.filter(pk__in=own).values_list("public_id", flat=True)
            }
            levels = [
                {**level, "classes": [c for c in level["classes"] if c["id"] in mine]}
                for level in levels
            ]
            levels = [level for level in levels if level["classes"]]
        return Response(
            {
                "levels": levels,
                "summary": structure.summary(own),
                "templates": [
                    {"key": k, "label": v["label"]} for k, v in templates.CLASS_TEMPLATES.items()
                ],
                "groups": [{"key": k, "label": v} for k, v in templates.STAGE_GROUPS.items()],
            }
        )

    @extend_schema(
        tags=TAG,
        summary="Add a grade level (with sections)",
        request=s.LevelInputSerializer,
        responses={201: s.LevelSerializer},
    )
    def post(self, request):
        data = s.LevelInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        level = structure.create_level(
            data.validated_data, by=request.user, request=request._request
        )
        return Response(
            s.LevelSerializer(structure.levels_with_classes().get(pk=level.pk)).data,
            status=status.HTTP_201_CREATED,
        )


class LevelTemplateView(SchoolViewMixin, APIView):
    permission_required = ("classes", "create")

    @extend_schema(
        tags=TAG,
        summary="Start from a template (replaces the levels and classes; only before launch)",
        request=None,
    )
    def post(self, request):
        if SetupProgress.load().launched:
            raise ApiError(
                "Templates are for setting up. Change classes one by one now.",
                code="already_launched",
                status=409,
            )
        structure.apply_template(
            request.data.get("template", ""), by=request.user, request=request._request
        )
        return Response(
            {
                "levels": s.LevelSerializer(structure.levels_with_classes(), many=True).data,
                "summary": structure.summary(),
            }
        )


class LevelReorderView(SchoolViewMixin, APIView):
    permission_required = ("classes", "edit")

    @extend_schema(
        tags=TAG, summary="Drag to reorder: every level id, in the new order", request=None
    )
    def post(self, request):
        structure.reorder_levels(
            request.data.get("ids") or [], by=request.user, request=request._request
        )
        return Response(s.LevelSerializer(structure.levels_with_classes(), many=True).data)


class LevelDetailView(SchoolViewMixin, APIView):
    permission_required = {"PATCH": ("classes", "edit"), "DELETE": ("classes", "delete")}

    @extend_schema(
        tags=TAG,
        summary="Change a grade level",
        request=s.LevelInputSerializer,
        responses=s.LevelSerializer,
    )
    def patch(self, request, level_id):
        level = _get(GradeLevel, level_id, "That grade level doesn’t exist.")
        data = s.LevelInputSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        structure.update_level(
            level, data.validated_data, by=request.user, request=request._request
        )
        return Response(s.LevelSerializer(structure.levels_with_classes().get(pk=level.pk)).data)

    @extend_schema(tags=TAG, summary="Delete a grade level and its classes", responses={204: None})
    def delete(self, request, level_id):
        structure.delete_level(
            _get(GradeLevel, level_id, "That grade level doesn’t exist."),
            by=request.user,
            request=request._request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


def _classes():
    return SchoolClass.objects.select_related("level", "class_teacher__user", "campus")


def _own_ids(view) -> list[int] | None:
    """A teacher's classes (class teacher of, or teaching a subject in); None for everyone
    else, who sees every class."""
    from apps.people.services import scope

    if view.account.role.data_scope == "own_classes":
        return scope.class_ids_for(view.account)
    return None


def _mine(view, queryset):
    """Teachers see only the classes they're class teacher of or teach a subject in; staff
    limited to campuses (or the campus switcher), only those campuses' classes."""
    from apps.campuses.services import limit_classes

    ids = _own_ids(view)
    queryset = limit_classes(view.account, queryset)
    return queryset if ids is None else queryset.filter(pk__in=ids)


def _roles(view) -> dict[int, dict]:
    """A teacher's part in each of their classes: class teacher, and the subjects taught."""
    from apps.academics.models import ClassSubject

    roles: dict[int, dict] = {}
    for pk in SchoolClass.objects.filter(class_teacher=view.account).values_list("pk", flat=True):
        roles.setdefault(pk, {"class_teacher": False, "subjects": []})["class_teacher"] = True
    for pk, subject in ClassSubject.objects.filter(teacher__account=view.account).values_list(
        "school_class_id", "subject__name"
    ):
        roles.setdefault(pk, {"class_teacher": False, "subjects": []})["subjects"].append(subject)
    for role in roles.values():
        role["subjects"].sort()
    return roles


def _access(view, school_class) -> dict:
    """What this person may do in the class (the class page's tabs follow it)."""
    from apps.academics.models import ClassSubject

    whole = view.account.role.data_scope == "all"
    leads = school_class.class_teacher_id == view.account.pk
    taught = list(
        ClassSubject.objects.filter(school_class=school_class, teacher__account=view.account)
        .select_related("subject")
        .values_list("subject__name", flat=True)
    )
    return {
        "class_teacher": leads,
        "subjects_taught": sorted(taught),
        "attendance": whole or leads,  # registers and attendance: the class teacher's
        "results": whole or leads,  # all subjects' results and report cards
    }


def _with_campus(view, values: dict, *, new: bool) -> dict:
    """Multi-Campus: a limited person's classes are on their campus; a new class takes the
    campus on the switcher when none is given."""
    from apps.campuses import services as campuses
    from apps.campuses.models import Campus

    if not campuses.on() or not Campus.objects.exists():
        values.pop("campus", None)
        return values
    if new and values.get("campus") is None:
        values["campus"] = campuses.chosen_campus(view.account)
    if "campus" in values or new:
        values["campus"] = campuses.check_campus(view.account, values.get("campus"))
    return values


class ClassListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("classes", "view"), "POST": ("classes", "create")}

    @extend_schema(
        tags=TAG,
        summary="Classes & sections (screen 06/02)",
        parameters=[
            OpenApiParameter("group", enum=list(templates.STAGE_GROUPS)),
            OpenApiParameter("q"),
        ],
        responses=s.ClassSerializer(many=True),
    )
    def get(self, request):
        from apps.campuses.services import class_ids, limits

        own = _own_ids(self)
        classes = list(_mine(self, structure.search_classes(request.query_params)))
        counted = own
        campus_limit = limits(self.account)
        if campus_limit is not None:
            in_campus = class_ids(campus_limit)
            counted = in_campus if own is None else [i for i in own if i in in_campus]
        rows = s.ClassSerializer(classes, many=True).data
        if own is not None:  # "My classes": what the teacher does in each
            roles = _roles(self)
            empty = {"class_teacher": False, "subjects": []}
            rows = [
                {**row, "mine": roles.get(c.pk, empty)}
                for row, c in zip(rows, classes, strict=True)
            ]
        return Response({"summary": structure.summary(counted), "results": rows})

    @extend_schema(
        tags=TAG,
        summary="Add class / section (screen 06/10)",
        request=s.ClassInputSerializer,
        responses={201: s.ClassSerializer},
    )
    def post(self, request):
        data = s.ClassInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = _with_campus(self, dict(data.validated_data), new=True)
        school_class = structure.create_class(values, by=request.user, request=request._request)
        return Response(
            s.ClassSerializer(_classes().get(pk=school_class.pk)).data,
            status=status.HTTP_201_CREATED,
        )


class ClassDetailView(SchoolViewMixin, APIView):
    permission_required = {
        "GET": ("classes", "view"),
        "PATCH": ("classes", "edit"),
        "DELETE": ("classes", "delete"),
    }

    @extend_schema(tags=TAG, summary="One class", responses=s.ClassSerializer)
    def get(self, request, class_id):
        school_class = _get(
            SchoolClass, class_id, "That class doesn’t exist.", _mine(self, _classes())
        )
        return Response(
            {**s.ClassSerializer(school_class).data, "access": _access(self, school_class)}
        )

    @extend_schema(
        tags=TAG,
        summary="Change a class",
        request=s.ClassInputSerializer,
        responses=s.ClassSerializer,
    )
    def patch(self, request, class_id):
        school_class = _get(
            SchoolClass, class_id, "That class doesn’t exist.", _mine(self, _classes())
        )
        data = s.ClassInputSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        values = _with_campus(self, dict(data.validated_data), new=False)
        structure.update_class(school_class, values, by=request.user, request=request._request)
        return Response(s.ClassSerializer(_classes().get(pk=school_class.pk)).data)

    @extend_schema(tags=TAG, summary="Delete a class", responses={204: None})
    def delete(self, request, class_id):
        structure.delete_class(
            _get(SchoolClass, class_id, "That class doesn’t exist."),
            by=request.user,
            request=request._request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class StaffOptionsView(SchoolViewMixin, APIView):
    """For "Class teacher" and "Head of department" pickers."""

    permission_required = ("classes", "view")

    @extend_schema(tags=TAG, summary="Staff who can be class teachers or heads")
    def get(self, request):
        accounts = (
            SchoolAccount.objects.select_related("user", "role")
            .filter(role__kind="staff")
            .exclude(status=SchoolAccount.Status.SUSPENDED)
            .order_by("user__full_name")
        )
        return Response(
            [{**s.person(a), "role": a.role.name, "status": a.status} for a in accounts]
        )


# --- departments ----------------------------------------------------------------------------------


def _departments():
    from django.db.models import Count, Q

    return Department.objects.select_related("head__user").annotate(
        staff_count=Count(
            "staff",
            filter=Q(staff__deleted_at__isnull=True) & ~Q(staff__status="former"),
            distinct=True,
        ),
        subject_count=Count("subjects", filter=Q(subjects__deleted_at__isnull=True), distinct=True),
    )


class DepartmentListView(SchoolViewMixin, APIView):
    permission_required = {"GET": SETUP_VIEW, "POST": SETUP_EDIT}

    @extend_schema(tags=TAG, summary="Departments", responses=s.DepartmentSerializer(many=True))
    def get(self, request):
        return Response(
            {
                "results": s.DepartmentSerializer(_departments(), many=True).data,
                "suggestions": list(templates.DEFAULT_DEPARTMENTS),
            }
        )

    @extend_schema(
        tags=TAG,
        summary="Add a department",
        request=s.DepartmentInputSerializer,
        responses={201: s.DepartmentSerializer},
    )
    def post(self, request):
        data = s.DepartmentInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        department = structure.create_department(
            data.validated_data, by=request.user, request=request._request
        )
        return Response(
            s.DepartmentSerializer(_departments().get(pk=department.pk)).data,
            status=status.HTTP_201_CREATED,
        )


class DepartmentDetailView(SchoolViewMixin, APIView):
    permission_required = {"PATCH": SETUP_EDIT, "DELETE": SETUP_EDIT}

    @extend_schema(
        tags=TAG,
        summary="Rename a department or set its head",
        request=s.DepartmentInputSerializer,
        responses=s.DepartmentSerializer,
    )
    def patch(self, request, department_id):
        department = _get(Department, department_id, "That department doesn’t exist.")
        data = s.DepartmentInputSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        structure.update_department(
            department, data.validated_data, by=request.user, request=request._request
        )
        return Response(s.DepartmentSerializer(_departments().get(pk=department.pk)).data)

    @extend_schema(tags=TAG, summary="Delete a department", responses={204: None})
    def delete(self, request, department_id):
        structure.delete_department(
            _get(Department, department_id, "That department doesn’t exist."),
            by=request.user,
            request=request._request,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
