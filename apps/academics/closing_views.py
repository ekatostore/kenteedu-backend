"""Close term & start the next (screen 06/12): GET the checks, POST to close, reopen."""

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.core.errors import NotFoundError

from .models import Term
from .services import closing

TAG = ["School · academics"]
SETUP_EDIT = ("academic_setup", "edit")


class TermInput(serializers.Serializer):
    name = serializers.CharField(max_length=30, required=False, allow_blank=True)
    starts_on = serializers.DateField()
    ends_on = serializers.DateField()
    break_starts_on = serializers.DateField(required=False, allow_null=True)
    break_ends_on = serializers.DateField(required=False, allow_null=True)


class NextYearInput(serializers.Serializer):
    """An existing draft year (id), or a new one (name, dates, terms)."""

    id = serializers.UUIDField(required=False)
    name = serializers.CharField(max_length=9, required=False)
    starts_on = serializers.DateField(required=False)
    ends_on = serializers.DateField(required=False)
    terms = TermInput(many=True, required=False)

    def validate(self, attrs):
        if not attrs.get("id") and not all(
            attrs.get(k) for k in ("name", "starts_on", "ends_on", "terms")
        ):
            raise serializers.ValidationError("Choose a year, or give its name, dates and terms.")
        return attrs


class CloseInput(serializers.Serializer):
    force = serializers.BooleanField(default=False)  # "Close term anyway"
    starts_on = serializers.DateField(required=False)  # the next term's dates
    ends_on = serializers.DateField(required=False)
    keep_timetable = serializers.BooleanField(default=True)
    keep_teachers = serializers.BooleanField(default=True)
    next_year = NextYearInput(required=False)


def _term(term_id) -> Term:
    found = Term.objects.select_related("year").filter(public_id=term_id).first()
    if found is None:
        raise NotFoundError("That term doesn’t exist.")
    return found


def _whole_school(view) -> None:
    if view.account.role.data_scope != "all":
        raise PermissionDenied("Only staff who see the whole school can close a term.")


def _ref(term: Term | None) -> dict | None:
    if term is None:
        return None
    return {
        "id": str(term.public_id),
        "name": term.name,
        "year": term.year.name,
        "starts_on": term.starts_on,
        "ends_on": term.ends_on,
        "closed_at": term.closed_at,
    }


class CloseTermView(SchoolViewMixin, APIView):
    permission_required = SETUP_EDIT

    @extend_schema(tags=TAG, summary="Close term: the checks and what carries over (06/12)")
    def get(self, request, term_id):
        _whole_school(self)
        term = _term(term_id)
        following = closing.next_term(term)
        return Response(
            {
                "term": _ref(term),
                "checks": closing.checks(term, school=self.school),
                "next_term": _ref(following),
                "is_last_term": following is None,
                "defaults": {"keep_timetable": True, "keep_teachers": True},
            }
        )

    @extend_schema(tags=TAG, summary="Close the term and start the next", request=CloseInput)
    def post(self, request, term_id):
        _whole_school(self)
        data = CloseInput(data=request.data)
        data.is_valid(raise_exception=True)
        result = closing.close(
            _term(term_id),
            dict(data.validated_data),
            school=self.school,
            by=request.user,
            request=request._request,
        )
        return Response(
            {
                "term": _ref(result["term"]),
                "next_term": _ref(result["next_term"]),
                "new_year": (
                    {"id": str(result["new_year"].public_id), "name": result["new_year"].name}
                    if result["new_year"]
                    else None
                ),
                "timetables_copied": result["timetables_copied"],
                "teacher_assignments_cleared": result["teacher_assignments_cleared"],
                "closed_with_warnings": result["closed_with_warnings"],
            }
        )


class ReopenTermView(SchoolViewMixin, APIView):
    permission_required = SETUP_EDIT

    @extend_schema(
        tags=TAG, summary="Reopen a closed term (unlocks attendance and results)", request=None
    )
    def post(self, request, term_id):
        _whole_school(self)
        term = closing.reopen(_term(term_id), by=request.user, request=request._request)
        return Response(_ref(term))
