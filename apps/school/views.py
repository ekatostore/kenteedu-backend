"""Setup wizard (screens 03–08), Settings → General and Modules, and the school logo.
School addresses only."""

from django.http import HttpResponse
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.academics import templates as academic_templates
from apps.academics.serializers import (
    DepartmentSerializer,
    LevelSerializer,
    ScaleSerializer,
    YearInputSerializer,
    YearSerializer,
)
from apps.academics.services import grading, structure, years
from apps.access.authentication import PublicSchoolView, SchoolViewMixin
from apps.core.errors import ApiError, NotFoundError

from . import serializers as s
from .services import profile as profile_service
from .services import setup

TAGS = {"setup": ["School · setup wizard"], "settings": ["School · settings"]}
SETTINGS_VIEW = ("settings", "view")
SETTINGS_EDIT = ("settings", "edit")


def _draft(request) -> bool:
    """ "Save as draft" keeps what's there without ticking the step off."""
    return bool(request.data.get("draft")) if hasattr(request.data, "get") else False


def _done(request, step: str) -> None:
    if not _draft(request):
        setup.mark_done(step)


# --- Settings → General ------------------------------------------------------------------------


class GeneralView(SchoolViewMixin, APIView):
    permission_required = {"GET": SETTINGS_VIEW, "PATCH": SETTINGS_EDIT}

    @extend_schema(
        tags=TAGS["settings"],
        summary="School profile (Settings → General)",
        responses=s.ProfileSerializer,
    )
    def get(self, request):
        return Response(s.ProfileSerializer(profile_service.profile(self.school)).data)

    @extend_schema(
        tags=TAGS["settings"],
        summary="Save the school profile",
        request=s.ProfileSerializer,
        responses=s.ProfileSerializer,
    )
    def patch(self, request):
        record = profile_service.profile(self.school)
        data = s.ProfileSerializer(record, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        record = profile_service.update(
            self.school, data.validated_data, by=request.user, request=request._request
        )
        return Response(s.ProfileSerializer(record).data)


class ModulesView(SchoolViewMixin, APIView):
    permission_required = {"GET": SETTINGS_VIEW, "PUT": SETTINGS_EDIT}

    @extend_schema(tags=TAGS["settings"], summary="Modules: core and optional (on/off)")
    def get(self, request):
        return Response(profile_service.module_state(self.school))

    @extend_schema(
        tags=TAGS["settings"],
        summary="Turn optional modules on or off",
        request=s.ModulesSerializer,
    )
    def put(self, request):
        data = s.ModulesSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        return Response(
            profile_service.set_modules(
                self.school,
                data.validated_data["enabled"],
                by=request.user,
                request=request._request,
            )
        )


class LogoUploadView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        tags=TAGS["settings"],
        summary="Upload the logo (multipart field “logo”: square PNG ≥ 512 px, or SVG)",
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {"logo": {"type": "string", "format": "binary"}},
            }
        },
    )
    def post(self, request):
        upload = request.FILES.get("logo")
        if upload is None:
            raise ApiError(
                "Choose a file to upload.",
                code="invalid_logo",
                extra={"logo": ["Choose a file to upload."]},
            )
        if upload.size > 1024 * 1024:
            raise ApiError(
                "Use a logo under 1 MB.",
                code="invalid_logo",
                extra={"logo": ["Use a logo under 1 MB."]},
            )
        logo = profile_service.upload_logo(upload.read(), by=request.user, request=request._request)
        return Response(
            {
                "content_type": logo.content_type,
                "width": logo.width,
                "height": logo.height,
                "url": "/api/v1/school/logo/",
                "version": logo.sha256[:12],
            },
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(tags=TAGS["settings"], summary="Remove the logo", responses={204: None})
    def delete(self, request):
        profile_service.remove_logo(by=request.user, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class LogoView(PublicSchoolView, APIView):
    """The crest on sign-in pages, report cards and the app. Public on the school's address."""

    permission_classes = [AllowAny]

    @extend_schema(tags=TAGS["settings"], summary="The school's logo (image)", responses=None)
    def get(self, request):
        logo = profile_service.current_logo()
        if logo is None:
            raise NotFoundError("This school hasn’t uploaded a logo.")
        etag = f'"{logo.sha256}"'
        if request.headers.get("If-None-Match") == etag:
            return HttpResponse(status=304)
        response = HttpResponse(bytes(logo.content), content_type=logo.content_type)
        response["ETag"] = etag
        response["Cache-Control"] = "public, max-age=300"
        response["X-Content-Type-Options"] = "nosniff"
        # An SVG opened on its own can't run anything.
        response["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        )
        return response


# --- the setup wizard ----------------------------------------------------------------------------


class SetupView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS["setup"], summary="Where the wizard is (steps done, next step)")
    def get(self, request):
        return Response(setup.state())


class SetupProfileView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(
        tags=TAGS["setup"], summary="Step 1: school profile", responses=s.ProfileSerializer
    )
    def get(self, request):
        return Response(s.ProfileSerializer(profile_service.profile(self.school)).data)

    @extend_schema(
        tags=TAGS["setup"],
        summary="Save step 1 (draft: true to keep it open)",
        request=s.ProfileSerializer,
        responses=s.ProfileSerializer,
    )
    def put(self, request):
        record = profile_service.profile(self.school)
        # Fields left out keep their saved values; Continue (not a draft) needs the basics.
        data = s.ProfileSerializer(record, data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        if not _draft(request):
            missing = {
                f: ["This is required."]
                for f in ("name", "email", "phone")
                if not (values[f] if f in values else getattr(record, f))
            }
            if missing:
                raise ApiError(
                    "Please check the highlighted fields.", code="validation_error", extra=missing
                )
        record = profile_service.update(
            self.school, values, by=request.user, request=request._request
        )
        _done(request, "profile")
        return Response(s.ProfileSerializer(record).data)


def _academic_year_body() -> dict:
    year = years.current_year()
    scale = (
        grading.GradingScale.objects.filter(is_default=True)
        .prefetch_related("bands", "levels")
        .first()
    )
    return {
        "year": YearSerializer(year).data if year else None,
        "grading": ScaleSerializer(scale).data if scale else None,
        "presets": [grading.preset(key) for key in academic_templates.GRADING_TEMPLATES],
        "suggested_preset": "ges_basic",
    }


class SetupAcademicYearView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS["setup"], summary="Step 2: year, terms and grading")
    def get(self, request):
        return Response(_academic_year_body())

    @extend_schema(
        tags=TAGS["setup"],
        summary="Save step 2: {year: {...}, grading: {preset, class_score_weight, exam_weight}}",
        request=None,
    )
    def put(self, request):
        body = request.data
        year_data = YearInputSerializer(data=body.get("year") or {})
        year_data.is_valid(raise_exception=True)
        current = years.current_year()
        if current is not None and current.name != year_data.validated_data["name"].strip():
            current = None  # a different year: create it (it becomes current)
        years.save_year(
            {**year_data.validated_data, "make_current": True},
            year=current,
            by=request.user,
            request=request._request,
        )
        choice = body.get("grading") or {}
        preset_key = choice.get("preset") or "ges_basic"
        values = grading.preset(preset_key)
        values["class_score_weight"] = int(choice.get("class_score_weight", 30))
        values["exam_weight"] = int(choice.get("exam_weight", 70))
        values["is_default"] = True
        existing = grading.GradingScale.objects.filter(template=preset_key).first()
        scale = grading.save_scale(
            values, scale=existing, by=request.user, request=request._request
        )
        grading.apply_to_groups(scale, values["groups"])
        _done(request, "academic_year")
        return Response(_academic_year_body())


class SetupModulesView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS["setup"], summary="Step 3: modules")
    def get(self, request):
        return Response(profile_service.module_state(self.school))

    @extend_schema(tags=TAGS["setup"], summary="Save step 3", request=s.ModulesSerializer)
    def put(self, request):
        data = s.ModulesSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        state = profile_service.set_modules(
            self.school, data.validated_data["enabled"], by=request.user, request=request._request
        )
        _done(request, "modules")
        return Response(state)


def _classes_body(school) -> dict:
    from apps.academics.models import Department

    record = profile_service.profile(school)
    return {
        "levels": LevelSerializer(structure.levels_with_classes(), many=True).data,
        "departments": DepartmentSerializer(
            Department.objects.select_related("head__user"), many=True
        ).data,
        "department_suggestions": list(academic_templates.DEFAULT_DEPARTMENTS),
        "summary": structure.summary(),
        "templates": [
            {"key": k, "label": v["label"]} for k, v in academic_templates.CLASS_TEMPLATES.items()
        ],
        "suggested_template": academic_templates.TEMPLATE_FOR_SCHOOL_TYPE.get(
            record.school_type, "ghana_basic"
        ),
    }


class SetupClassesView(SchoolViewMixin, APIView):
    """Step 4. Levels and classes are edited with the /academics/ endpoints (templates,
    add, reorder); this saves the departments and ticks the step off."""

    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS["setup"], summary="Step 4: grade levels, classes, departments")
    def get(self, request):
        return Response(_classes_body(self.school))

    @extend_schema(
        tags=TAGS["setup"], summary="Save step 4: {departments: [names], draft}", request=None
    )
    def put(self, request):
        names = request.data.get("departments")
        if names is not None:
            if not isinstance(names, list) or len(names) > 40:
                raise ApiError("Send the departments as a list of names.", code="invalid")
            structure.save_departments(
                [str(n)[:60] for n in names], by=request.user, request=request._request
            )
        if not _draft(request) and not structure.summary()["classes"]:
            raise ApiError("Add at least one class, or start from a template.", code="no_classes")
        _done(request, "classes")
        return Response(_classes_body(self.school))


def _team_body(school) -> dict:
    return {
        "rows": setup.team_rows(),
        "roles": [
            {
                "key": role.key,
                "name": role.name,
                "description": role.description,
                "module": role.module or None,
            }
            for role in setup.team_roles(school)
        ],
    }


class SetupTeamView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS["setup"], summary="Step 5: the team to invite at launch")
    def get(self, request):
        return Response(_team_body(self.school))

    @extend_schema(
        tags=TAGS["setup"],
        summary="Save step 5 (nobody is invited until launch)",
        request=s.TeamSerializer,
    )
    def put(self, request):
        data = s.TeamSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        setup.save_team(self.school, data.validated_data["rows"])
        _done(request, "team")
        return Response(_team_body(self.school))


class SetupReviewView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(tags=TAGS["setup"], summary="Step 6: review")
    def get(self, request):
        return Response(setup.review(self.school))


class LaunchView(SchoolViewMixin, APIView):
    permission_required = SETTINGS_EDIT

    @extend_schema(
        tags=TAGS["setup"],
        summary="Launch the school (sends the invitations)",
        request=s.LaunchSerializer,
    )
    def post(self, request):
        data = s.LaunchSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        result = setup.launch(
            self.school,
            by=request.user,
            confirm=data.validated_data["confirm"],
            request=request._request,
        )
        return Response(result)
