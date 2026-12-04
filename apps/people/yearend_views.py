"""Year end: promote students (screen 05/08) and print student ID cards (05/12)."""

from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.academics.models import AcademicYear, SchoolClass
from apps.academics.services.years import current_year
from apps.access.authentication import SchoolViewMixin
from apps.core.errors import ApiError, NotFoundError
from apps.tenancy.context import on_commit

from . import idcard_rules
from . import promotion_rules as rules
from .models import PromotionRun, Student
from .services import idcards, promotion, scope

TAG = ["School · year end"]
EDIT = ("students", "edit")


def _whole_school(view) -> None:
    if view.account.role.data_scope != "all":
        raise PermissionDenied("Only staff who see the whole school can promote students.")


def _year(public_id, label: str) -> AcademicYear:
    found = AcademicYear.objects.filter(public_id=public_id).first() if public_id else None
    if found is None:
        raise ApiError(f"Choose the {label} year.", code="invalid_year")
    return found


def _class_ref(school_class) -> dict | None:
    if school_class is None:
        return None
    return {"id": str(school_class.public_id), "name": school_class.name}


def _target_out(target, classes: dict) -> str | None:
    if target == rules.GRADUATE:
        return rules.GRADUATE
    return str(classes[target].public_id) if target in classes else None


def _targets_in(raw: dict | None) -> dict:
    """{class public id: class public id | "graduate"} → database ids."""
    if not raw:
        return {}
    ids = dict(SchoolClass.objects.values_list("public_id", "pk"))
    by_text = {str(k): v for k, v in ids.items()}
    found = {}
    for source, target in raw.items():
        if str(source) not in by_text:
            raise ApiError("A class in the plan doesn’t exist.", code="invalid_plan")
        if target == rules.GRADUATE:
            found[by_text[str(source)]] = rules.GRADUATE
        elif str(target) in by_text:
            found[by_text[str(source)]] = by_text[str(target)]
        else:
            raise ApiError("A class in the plan doesn’t exist.", code="invalid_plan")
    return found


def _include_in(raw) -> list[int] | None:
    if raw is None:
        return None
    ids = {str(k): v for k, v in SchoolClass.objects.values_list("public_id", "pk")}
    return [ids[str(x)] for x in raw if str(x) in ids]


class PlanInput(serializers.Serializer):
    from_year = serializers.UUIDField()
    to_year = serializers.UUIDField()
    rule = serializers.ChoiceField(list(rules.RULES), default="all_unless_marked")
    pass_mark = serializers.FloatField(required=False, allow_null=True, min_value=0, max_value=100)
    targets = serializers.DictField(child=serializers.CharField(), required=False)
    include = serializers.ListField(child=serializers.UUIDField(), required=False, allow_null=True)
    keep_class_teachers = serializers.BooleanField(default=False)
    notify_guardians = serializers.BooleanField(default=True)

    def validate(self, attrs):
        if attrs["rule"] == "by_results" and attrs.get("pass_mark") is None:
            raise serializers.ValidationError({"pass_mark": ["Give the pass mark."]})
        return attrs


def _run_data(run: PromotionRun | None) -> dict | None:
    if run is None:
        return None
    problem = promotion.undo_problem(run) if run.status == PromotionRun.Status.DONE else None
    return {
        "id": str(run.public_id),
        "status": run.status,
        "status_label": run.get_status_display(),
        "from_year": run.from_year.name,
        "to_year": run.to_year.name,
        "counts": run.counts,
        "error": run.error,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
        "can_undo": run.status == PromotionRun.Status.DONE and problem is None,
        "undo_blocked_because": problem,
    }


class PromotionView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(
        tags=TAG,
        summary="Promotion preview: class by class, and the summary (05/08)",
        parameters=[
            OpenApiParameter("from_year"),
            OpenApiParameter("to_year"),
            OpenApiParameter("rule", enum=list(rules.RULES)),
            OpenApiParameter("pass_mark"),
        ],
    )
    def get(self, request):
        _whole_school(self)
        params = request.query_params
        from_year = (
            _year(params["from_year"], "from") if params.get("from_year") else current_year()
        )
        if from_year is None:
            raise ApiError("Set up an academic year first.", code="invalid_year")
        to_year = (
            _year(params["to_year"], "to")
            if params.get("to_year")
            else AcademicYear.objects.filter(starts_on__gt=from_year.starts_on)
            .order_by("starts_on")
            .first()
        )
        rule = params.get("rule", "all_unless_marked")
        pass_mark = float(params["pass_mark"]) if params.get("pass_mark") else None
        planned = promotion.plan(from_year, rule=rule, pass_mark=pass_mark)
        classes = {c.pk: c for c in SchoolClass.objects.select_related("level")}
        final = promotion.last_term(from_year)
        return Response(
            {
                "from_year": {"id": str(from_year.public_id), "name": from_year.name},
                "to_year": (
                    {"id": str(to_year.public_id), "name": to_year.name} if to_year else None
                ),
                "rules": rules.RULES,
                "rule": rule,
                "ready": bool(final and final.is_closed),
                "not_ready_because": (
                    None
                    if final and final.is_closed
                    else f"Promotion runs once {final.name if final else 'the last term'}"
                    " is closed."
                ),
                "classes": [
                    {
                        "class": _class_ref(row["class"]),
                        "students": row["students"],
                        "promote_to": _target_out(row["target"], classes),
                        "promoted": row["promoted"],
                        "repeating": row["repeating"],
                        "graduating": row["graduating"],
                        "leaving": row["leaving"],
                    }
                    for row in planned["rows"]
                ],
                "class_options": [
                    {**_class_ref(c), "level": c.level.name}
                    for c in sorted(classes.values(), key=lambda c: (c.level.position, c.section))
                ],
                "summary": planned["summary"],
                "problems": planned["problems"],
                "run": _run_data(promotion.live_run(from_year)),
            }
        )

    @extend_schema(tags=TAG, summary="Promote students (a background job)", request=PlanInput)
    def post(self, request):
        from .tasks import run_promotion

        _whole_school(self)
        data = PlanInput(data=request.data)
        data.is_valid(raise_exception=True)
        values = dict(data.validated_data)
        from_year = _year(values["from_year"], "from")
        to_year = _year(values["to_year"], "to")
        values["targets"] = _targets_in(values.get("targets"))
        values["include"] = _include_in(values.get("include"))
        run = promotion.start(from_year, to_year, values, by=request.user, request=request._request)
        school_pk = self.school.pk
        on_commit(lambda: run_promotion.delay(school_pk, run.pk))
        return Response(_run_data(run), status=status.HTTP_202_ACCEPTED)


def _run(run_id) -> PromotionRun:
    found = (
        PromotionRun.objects.select_related("from_year", "to_year").filter(public_id=run_id).first()
    )
    if found is None:
        raise NotFoundError("That promotion doesn’t exist.")
    return found


class PromotionRunView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(tags=TAG, summary="A promotion (poll while it runs)")
    def get(self, request, run_id):
        _whole_school(self)
        return Response(_run_data(_run(run_id)))


class PromotionUndoView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(
        tags=TAG,
        summary="Undo a promotion (before the new year has attendance or results)",
        request=None,
    )
    def post(self, request, run_id):
        _whole_school(self)
        run = promotion.undo(_run(run_id), by=request.user, request=request._request)
        return Response(_run_data(run))


class MarkInput(serializers.Serializer):
    student = serializers.UUIDField()
    year = serializers.UUIDField(required=False)
    outcome = serializers.ChoiceField(list(rules.MARKS), allow_null=True)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)


class PromotionMarksView(SchoolViewMixin, APIView):
    """Students marked repeating, leaving, or promoted despite the results rule."""

    permission_required = EDIT

    @extend_schema(
        tags=TAG,
        summary="Marked students",
        parameters=[OpenApiParameter("year"), OpenApiParameter("q")],
    )
    def get(self, request):
        year = (
            _year(request.query_params["year"], "")
            if request.query_params.get("year")
            else current_year()
        )
        if year is None:
            return Response([])
        visible = scope.students_for(self.account).values("pk")
        marks = promotion.marked_students(year, q=request.query_params.get("q", "")).filter(
            student__in=visible
        )
        return Response(
            [
                {
                    "student": {
                        "id": str(m.student.public_id),
                        "full_name": m.student.full_name,
                        "admission_number": m.student.admission_number,
                    },
                    "outcome": m.outcome,
                    "outcome_label": m.get_outcome_display(),
                    "note": m.note,
                }
                for m in marks
            ]
        )

    @extend_schema(
        tags=TAG, summary="Mark a student (outcome null clears the mark)", request=MarkInput
    )
    def put(self, request):
        data = MarkInput(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        year = _year(values["year"], "") if values.get("year") else current_year()
        student = scope.students_for(self.account).filter(public_id=values["student"]).first()
        if student is None or year is None:
            raise NotFoundError("That student doesn’t exist.")
        mark = promotion.set_mark(
            student, year, values["outcome"], note=values.get("note", ""), by=request.user
        )
        return Response(
            {"student": str(student.public_id), "outcome": mark.outcome if mark else None}
        )


# --- ID cards ---------------------------------------------------------------------------------


class IdCardsView(SchoolViewMixin, APIView):
    permission_required = ("students", "export")

    @extend_schema(
        tags=TAG,
        summary="Student ID cards for a class (PDF, 05/12)",
        parameters=[
            OpenApiParameter("class", required=True),
            OpenApiParameter("layout", enum=list(idcard_rules.LAYOUTS)),
            OpenApiParameter("side", enum=list(idcard_rules.SIDES)),
            OpenApiParameter("qr", enum=["1", "0"], description="QR code (1) or barcode (0)"),
        ],
        responses={(200, "application/pdf"): bytes},
    )
    def get(self, request):
        params = request.query_params
        layout = params.get("layout", "a4")
        side = params.get("side", "front")
        if layout not in idcard_rules.LAYOUTS or side not in idcard_rules.SIDES:
            raise ApiError("Choose a layout and side from the list.", code="invalid")
        school_class = SchoolClass.objects.filter(public_id=params.get("class")).first()
        allowed = scope.class_ids_for(self.account)
        if school_class is None or (
            self.account.role.data_scope != "all" and school_class.pk not in allowed
        ):
            raise NotFoundError("That class doesn’t exist.")
        year = current_year()
        if year is None:
            raise ApiError("Set up the academic year first.", code="invalid_year")
        content, count = idcards.render(
            school_class,
            year,
            school_slug=self.school.slug,
            layout=layout,
            side=side,
            use_qr=params.get("qr", "1") != "0",
            visible=scope.students_for(self.account),
            by=request.user,
            request=request._request,
        )
        response = HttpResponse(content, content_type="application/pdf")
        name = f"id-cards-{school_class.name}".replace(" ", "-").lower()
        response["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
        response["X-Card-Count"] = str(count)
        return response


class CheckCardInput(serializers.Serializer):
    token = serializers.CharField(max_length=200)


class CheckCardView(SchoolViewMixin, APIView):
    """Gate check-in: is this scanned card genuine, and is the student here this year?"""

    permission_required = ("students", "view")

    @extend_schema(tags=TAG, summary="Check a scanned ID card", request=CheckCardInput)
    def post(self, request):
        data = CheckCardInput(data=request.data)
        data.is_valid(raise_exception=True)
        found = idcards.check(data.validated_data["token"], school_slug=self.school.slug)
        if found is None:
            return Response({"genuine": False})
        student: Student = found["student"]
        return Response(
            {
                "genuine": True,
                "active": found["active"],
                "card_year": found["card_year"],
                "student": {
                    "id": str(student.public_id),
                    "full_name": student.full_name,
                    "admission_number": student.admission_number,
                    "status": student.status,
                },
                "class_name": found["class_name"],
            }
        )
