"""Exams API (school addresses only): assessments (06/06), gradebook (06/07), report cards
(06/08), exam timetable (06/14), results approval (06/16), teacher progress, settings."""

from django.db.models import Q
from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.academics.models import ClassSubject, GradeLevel, GradingScale, SchoolClass
from apps.academics.templates import STAGE_GROUPS
from apps.access.authentication import SchoolViewMixin
from apps.audit.services import record_event
from apps.core.errors import ApiError, NotFoundError
from apps.people.models import Student
from apps.people.services import scope
from apps.timetable.services import term_for

from . import rules
from . import serializers as s
from .models import Assessment, ExamPaper, GradeSheet, ReportSettings
from .services import approval, assessments, common, gradebook, papers, pdf, reports

TAG = ["School · exams"]
TERM = OpenApiParameter("term", description="Term id (default: the current term)")


def _query(serializer_class, data):
    found = serializer_class(data=data)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _assessment(assessment_id) -> Assessment:
    found = (
        Assessment.objects.select_related("term__year", "subject")
        .filter(public_id=assessment_id)
        .first()
    )
    if found is None:
        raise NotFoundError("We couldn’t find that assessment.")
    return found


def _class(view, school_class: SchoolClass) -> SchoolClass:
    if not common.visible_classes(view.account).filter(pk=school_class.pk).exists():
        raise NotFoundError("We couldn’t find that class.")
    return school_class


# --- settings and options ---------------------------------------------------------------------


class SettingsView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("report_cards", "view"), "PUT": ("settings", "edit")}

    @extend_schema(tags=TAG, summary="Report card settings", responses=s.ReportSettingsSerializer)
    def get(self, request):
        return Response(s.ReportSettingsSerializer(ReportSettings.load()).data)

    @extend_schema(
        tags=TAG,
        summary="Change report card settings",
        request=s.ReportSettingsSerializer,
        responses=s.ReportSettingsSerializer,
    )
    def put(self, request):
        data = s.ReportSettingsSerializer(ReportSettings.load(), data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        data.save()
        record_event(
            "exams.settings_saved",
            actor=request.user,
            summary="Report card settings",
            request=request._request,
        )
        return Response(data.data)


class OptionsView(SchoolViewMixin, APIView):
    """What the New assessment form chooses from."""

    permission_required = ("exams", "view")

    @extend_schema(tags=TAG, summary="Assessment form options", parameters=[TERM])
    def get(self, request):
        term = term_for(request.query_params.get("term"))
        whole = common.whole_school(self.account)
        kinds = list(rules.KINDS) if whole else list(assessments.TEACHER_KINDS)
        components = list(rules.COMPONENTS) if whole else list(assessments.TEACHER_COMPONENTS)
        teaching = []
        if not whole:
            # The New assessment form's Subject → Classes pickers for a subject teacher.
            rows = (
                ClassSubject.objects.filter(
                    teacher__account=self.account, school_class__deleted_at__isnull=True
                )
                .select_related("subject", "school_class__level")
                .order_by("subject__name", "school_class__level__position", "school_class__section")
            )
            by_subject: dict = {}
            for row in rows:
                entry = by_subject.setdefault(
                    row.subject_id, {"subject": s.ref(row.subject, row.subject.name), "classes": []}
                )
                entry["classes"].append(s.ref(row.school_class, row.school_class.name))
            teaching = list(by_subject.values())
        levels = GradeLevel.objects.order_by("position")
        groups = {}
        for level in levels:
            groups.setdefault(level.group, []).append(level)
        return Response(
            {
                "term": {
                    "id": str(term.public_id),
                    "name": term.name,
                    "year": term.year.name,
                    "starts_on": term.starts_on,
                    "ends_on": term.ends_on,
                },
                "terms": [
                    {"id": str(t.public_id), "name": f"{t.name} · {t.year.short_name}"}
                    for t in term.year.terms.all()
                ],
                "kinds": [{"key": k, "label": rules.KINDS[k]} for k in kinds],
                "components": [{"key": k, "label": rules.COMPONENTS[k]} for k in components],
                "whole_school": whole,
                "teaching": teaching,
                "groups": [
                    {
                        "key": g,
                        "label": f"All {STAGE_GROUPS.get(g, g)}",
                        "levels": [
                            {"id": str(level.public_id), "name": level.name} for level in items
                        ],
                    }
                    for g, items in groups.items()
                ],
            }
        )


# --- assessments --------------------------------------------------------------------------------


def _teacher_rules(view, term, values: dict, assessment=None) -> None:
    """Admins and the exams office set anything; teachers their own class work."""
    if common.whole_school(view.account):
        return
    assessments.check_teacher(view.account, term, values, assessment=assessment)


def _own_assessment(view, assessment: Assessment) -> None:
    if not common.whole_school(view.account) and assessment.created_by_id != view.request.user.pk:
        raise ApiError(
            "Only the person who set this assessment (or an admin) can change it.",
            code="permission_denied",
            status=403,
        )


def _admin_only(view) -> None:
    if not common.whole_school(view.account):
        raise ApiError(
            "Only the exams office or an admin can change the exam timetable.",
            code="permission_denied",
            status=403,
        )


class AssessmentListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("exams", "view"), "POST": ("exams", "create")}

    @extend_schema(
        tags=TAG,
        summary="Exams & assessments (06/06)",
        parameters=[
            TERM,
            OpenApiParameter("status", enum=list(assessments.STATUSES)),
            OpenApiParameter("q"),
        ],
    )
    def get(self, request):
        term = term_for(request.query_params.get("term"))
        from apps.campuses.services import limits

        classes = (
            None
            if common.whole_school(self.account) and limits(self.account) is None
            else common.visible_classes(self.account)
        )
        rows = assessments.listing(
            term,
            status=request.query_params.get("status", ""),
            q=request.query_params.get("q", ""),
            classes=classes,
        )
        scale = GradingScale.objects.order_by("-is_default", "name").first()
        weights = {"class": scale.class_score_weight, "exam": scale.exam_weight} if scale else None
        return Response(
            {
                "term": {"id": str(term.public_id), "name": term.name},
                "weights": weights,
                "results": [s.assessment_data(r, account=self.account) for r in rows],
            }
        )

    @extend_schema(tags=TAG, summary="New assessment", request=s.AssessmentInputSerializer)
    def post(self, request):
        values = _query(s.AssessmentInputSerializer, request.data)
        term = term_for(values.pop("term", None))
        _teacher_rules(self, term, values)
        created = assessments.create(term, values, by=request.user, request=request._request)
        row = next(r for r in assessments.listing(term) if r["assessment"].pk == created.pk)
        return Response(
            s.assessment_data(row, account=self.account), status=status.HTTP_201_CREATED
        )


class AssessmentDetailView(SchoolViewMixin, APIView):
    permission_required = {
        "GET": ("exams", "view"),
        "PATCH": ("exams", "edit"),
        # A teacher removes their own class test (with no scores yet) without needing the
        # Delete permission; anyone else's needs it (and whole-school scope).
        "DELETE": ("exams", "create"),
    }

    def _row(self, assessment):
        return next(
            r for r in assessments.listing(assessment.term) if r["assessment"].pk == assessment.pk
        )

    @extend_schema(tags=TAG, summary="An assessment")
    def get(self, request, assessment_id):
        return Response(
            s.assessment_data(self._row(_assessment(assessment_id)), account=self.account)
        )

    @extend_schema(tags=TAG, summary="Change an assessment", request=s.AssessmentUpdateSerializer)
    def patch(self, request, assessment_id):
        assessment = _assessment(assessment_id)
        _own_assessment(self, assessment)
        values = _query(s.AssessmentUpdateSerializer, request.data)
        _teacher_rules(self, assessment.term, values, assessment)
        assessments.update(assessment, values, by=request.user, request=request._request)
        return Response(
            s.assessment_data(self._row(_assessment(assessment_id)), account=self.account)
        )

    @extend_schema(tags=TAG, summary="Delete an assessment (no scores yet)")
    def delete(self, request, assessment_id):
        assessment = _assessment(assessment_id)
        own = assessment.created_by_id == request.user.pk
        if not own and "delete" not in self.account.permission_map().get("exams", []):
            raise ApiError(
                "You don’t have permission to do that. Ask your School Admin if you need it.",
                code="permission_denied",
                status=403,
            )
        _own_assessment(self, assessment)
        assessments.delete(assessment, by=request.user, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- exam timetable -----------------------------------------------------------------------------


class PaperListView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("exams", "view"), "POST": ("exams", "edit")}

    @extend_schema(
        tags=TAG,
        summary="Exam timetable (06/14)",
        parameters=[OpenApiParameter("group", enum=list(STAGE_GROUPS))],
    )
    def get(self, request, assessment_id):
        assessment = _assessment(assessment_id)
        family = self.account.role.data_scope in {"own_children", "self"}
        if family and assessment.timetable_published_at is None:
            raise NotFoundError("This exam timetable isn’t published yet.")
        problems = [] if family else papers.clash_check(assessment)
        return Response(
            {
                "assessment": {
                    "id": str(assessment.public_id),
                    "name": assessment.name,
                    "starts_on": assessment.starts_on,
                    "ends_on": assessment.ends_on,
                    "published_at": assessment.timetable_published_at,
                },
                **papers.grid(assessment, group=request.query_params.get("group") or None),
                "papers": [] if family else [s.paper_data(p) for p in papers.papers(assessment)],
                # The papers this person invigilates (staff only).
                "my_papers": []
                if family
                else [
                    s.paper_data(p)
                    for p in papers.papers(assessment).filter(invigilators__account=self.account)
                ],
                "clashes": problems,
                "clash_check_passed": not problems,
            }
        )

    @extend_schema(tags=TAG, summary="Add paper", request=s.PaperInputSerializer)
    def post(self, request, assessment_id):
        _admin_only(self)
        assessment = _assessment(assessment_id)
        values = _query(s.PaperInputSerializer, request.data)
        paper = papers.save(assessment, values, by=request.user, school=self.school)
        return Response(
            {"paper": s.paper_data(paper), "clashes": papers.clash_check(assessment)},
            status=status.HTTP_201_CREATED,
        )


class PaperDetailView(SchoolViewMixin, APIView):
    permission_required = ("exams", "edit")

    def _paper(self, paper_id) -> ExamPaper:
        found = (
            ExamPaper.objects.select_related("assessment__term", "subject")
            .filter(public_id=paper_id)
            .first()
        )
        if found is None:
            raise NotFoundError("We couldn’t find that paper.")
        return found

    @extend_schema(tags=TAG, summary="Change a paper", request=s.PaperUpdateSerializer)
    def patch(self, request, paper_id):
        _admin_only(self)
        paper = self._paper(paper_id)
        values = _query(s.PaperUpdateSerializer, request.data)
        paper = papers.save(
            paper.assessment, values, paper=paper, by=request.user, school=self.school
        )
        return Response(
            {"paper": s.paper_data(paper), "clashes": papers.clash_check(paper.assessment)}
        )

    @extend_schema(tags=TAG, summary="Remove a paper")
    def delete(self, request, paper_id):
        _admin_only(self)
        papers.remove(self._paper(paper_id), by=request.user, school=self.school)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PublishTimetableView(SchoolViewMixin, APIView):
    permission_required = ("exams", "edit")

    @extend_schema(tags=TAG, summary="Publish to students & parents", request=None)
    def post(self, request, assessment_id):
        _admin_only(self)
        assessment = papers.publish(
            _assessment(assessment_id),
            by=request.user,
            request=request._request,
            school=self.school,
        )
        return Response({"published_at": assessment.timetable_published_at})


# --- gradebook ----------------------------------------------------------------------------------


def _sheet_context(view, data) -> tuple:
    values = _query(s.SheetQuerySerializer, data)
    school_class = _class(view, values["school_class"])
    term = term_for(values.get("term"))
    return term, school_class, values["subject"]


def _sheet_keys(values: dict) -> dict:
    keys = {
        "school_class": str(values["school_class"].public_id),
        "subject": str(values["subject"].public_id),
    }
    if values.get("term"):
        keys["term"] = str(values["term"])
    return keys


def _check_view(view, school_class, subject) -> None:
    if not common.can_view_sheet(view.account, school_class, subject):
        raise ApiError(
            f"Only the {subject.name} teacher and the class teacher of {school_class.name} "
            "(or an admin) can see these scores.",
            code="permission_denied",
            status=403,
        )


def _led_class(view, school_class: SchoolClass) -> SchoolClass:
    """Report cards and a class's results: its class teacher or whole-school staff."""
    _class(view, school_class)
    if not common.whole_school(view.account) and not common.leads(view.account, school_class):
        raise ApiError(
            f"Only {school_class.name}’s class teacher (or an admin) sees its report cards.",
            code="not_class_teacher",
            status=403,
        )
    return school_class


def _check_enter(view, school_class, subject) -> None:
    if not common.can_enter(view.account, school_class, subject):
        raise ApiError(
            f"Only the {subject.name} teacher for {school_class.name} (or an admin) "
            "can enter these scores.",
            code="permission_denied",
            status=403,
        )


class GradebookClassesView(SchoolViewMixin, APIView):
    """The Class and Subject pickers: what this person teaches (everything for admins)."""

    permission_required = ("exams", "view")

    @extend_schema(tags=TAG, summary="My class–subject gradebooks", parameters=[TERM])
    def get(self, request):
        term = term_for(request.query_params.get("term"))
        rows = ClassSubject.objects.select_related("school_class__level", "subject", "teacher")
        if not common.whole_school(self.account):
            # Their own subjects, and every subject of a class they're class teacher of.
            rows = rows.filter(
                Q(teacher__account=self.account) | Q(school_class__class_teacher=self.account)
            )
        statuses = {
            (g.school_class_id, g.subject_id): g.status
            for g in GradeSheet.objects.filter(term=term)
        }
        return Response(
            {
                "results": [
                    {
                        "school_class": s.ref(r.school_class, r.school_class.name),
                        "subject": s.ref(r.subject, r.subject.name),
                        "teacher": r.teacher.full_name if r.teacher else None,
                        "mine": bool(r.teacher and r.teacher.account_id == self.account.pk),
                        "status": statuses.get((r.school_class_id, r.subject_id), "draft"),
                    }
                    for r in rows.order_by(
                        "school_class__level__position", "school_class__section", "subject__name"
                    )
                ]
            }
        )


class GradebookView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("exams", "view"), "PUT": ("exams", "edit")}

    @extend_schema(
        tags=TAG,
        summary="Gradebook (06/07)",
        parameters=[
            OpenApiParameter("school_class", required=True),
            OpenApiParameter("subject", required=True),
            TERM,
        ],
    )
    def get(self, request):
        term, school_class, subject = _sheet_context(self, request.query_params)
        _check_view(self, school_class, subject)
        data = gradebook.build(term, school_class, subject)
        return Response(
            s.gradebook_data(data, can_edit=common.can_enter(self.account, school_class, subject))
        )

    @extend_schema(tags=TAG, summary="Save draft (autosave)", request=s.SaveSheetSerializer)
    def put(self, request):
        values = _query(s.SaveSheetSerializer, request.data)
        term, school_class, subject = _sheet_context(self, _sheet_keys(values))
        _check_enter(self, school_class, subject)
        conflicts: list[dict] = []
        gradebook.save(
            term,
            school_class,
            subject,
            scores=values.get("scores", []),
            remarks=values.get("remarks", {}),
            account=self.account,
            conflicts=conflicts,
        )
        data = s.gradebook_data(gradebook.build(term, school_class, subject), can_edit=True)
        data["conflicts"] = conflicts  # offline changes someone else got to first
        return Response(data)


class GradebookSubmitView(SchoolViewMixin, APIView):
    permission_required = ("exams", "edit")

    @extend_schema(tags=TAG, summary="Submit for approval", request=s.SheetQuerySerializer)
    def post(self, request):
        term, school_class, subject = _sheet_context(self, request.data)
        _check_enter(self, school_class, subject)
        gradebook.submit(
            term,
            school_class,
            subject,
            account=self.account,
            request=request._request,
            school=self.school,
        )
        return Response(
            s.gradebook_data(gradebook.build(term, school_class, subject), can_edit=True)
        )


class GradebookImportView(SchoolViewMixin, APIView):
    permission_required = ("exams", "edit")
    parser_classes = [MultiPartParser]

    @extend_schema(
        tags=TAG,
        summary="Import from Excel (.xlsx or .csv)",
        request={"multipart/form-data": s.ImportSheetSerializer},
    )
    def post(self, request):
        values = _query(s.ImportSheetSerializer, request.data)
        term, school_class, subject = _sheet_context(self, _sheet_keys(values))
        _check_enter(self, school_class, subject)
        upload = values["file"]
        if upload.size > 5 * 1024 * 1024:
            raise ApiError("Files can be up to 5 MB.", code="file_too_big")
        result = gradebook.import_file(
            term, school_class, subject, upload.read(), upload.name, account=self.account
        )
        data = s.gradebook_data(gradebook.build(term, school_class, subject), can_edit=True)
        return Response({"import": result, **data})


class GradebookExportView(SchoolViewMixin, APIView):
    permission_required = ("exams", "export")

    @extend_schema(
        tags=TAG,
        summary="Export the gradebook (CSV)",
        parameters=[
            OpenApiParameter("school_class", required=True),
            OpenApiParameter("subject", required=True),
            TERM,
        ],
        responses={(200, "text/csv"): bytes},
    )
    def get(self, request):
        term, school_class, subject = _sheet_context(self, request.query_params)
        _check_view(self, school_class, subject)
        record_event(
            "exams.gradebook_exported",
            actor=request.user,
            summary=f"{school_class.name} · {subject.name} · {term.name}",
            request=request._request,
        )
        return gradebook.export(term, school_class, subject)


class ProgressView(SchoolViewMixin, APIView):
    """Teacher dashboard → Grading progress."""

    permission_required = ("exams", "view")

    @extend_schema(tags=TAG, summary="My grading progress", parameters=[TERM])
    def get(self, request):
        term = term_for(request.query_params.get("term"))
        return Response({"results": reports.my_progress(self.account, term)})


# --- approval -----------------------------------------------------------------------------------


class ApprovalView(SchoolViewMixin, APIView):
    permission_required = ("exams", "view")

    @extend_schema(
        tags=TAG,
        summary="Results approval (06/16)",
        parameters=[TERM, OpenApiParameter("tab", enum=list(approval.TABS)), OpenApiParameter("q")],
    )
    def get(self, request):
        approval.check_approver(self.account)
        term = term_for(request.query_params.get("term"))
        tab = request.query_params.get("tab", "waiting")
        if tab not in approval.TABS:
            raise ApiError("Unknown tab.", code="invalid")
        data = approval.overview(
            term, tab=tab, q=request.query_params.get("q", ""), account=self.account
        )
        return Response(
            {
                "term": {"id": str(term.public_id), "name": term.name},
                "counts": data["counts"],
                "results": [s.approval_row(r) for r in data["results"]],
            }
        )


class ApproveView(SchoolViewMixin, APIView):
    permission_required = ("exams", "edit")

    @extend_schema(tags=TAG, summary="Approve selected", request=s.ApproveSerializer)
    def post(self, request):
        values = _query(s.ApproveSerializer, request.data)
        sheets = list(
            GradeSheet.objects.select_related("school_class__level", "subject", "term").filter(
                public_id__in=values["sheets"]
            )
        )
        done = approval.approve(
            sheets, account=self.account, request=request._request, school=self.school
        )
        return Response({"approved": done})


class ReturnView(SchoolViewMixin, APIView):
    permission_required = ("exams", "edit")

    @extend_schema(
        tags=TAG, summary="Send back for correction (or reopen)", request=s.ReturnSerializer
    )
    def post(self, request, sheet_id):
        values = _query(s.ReturnSerializer, request.data)
        sheet = (
            GradeSheet.objects.select_related("school_class__level", "subject", "term")
            .filter(public_id=sheet_id)
            .first()
        )
        if sheet is None:
            raise NotFoundError("We couldn’t find those results.")
        approval.send_back(
            sheet,
            values["note"],
            account=self.account,
            request=request._request,
            school=self.school,
        )
        return Response(s.sheet_info(sheet))


class RemindView(SchoolViewMixin, APIView):
    permission_required = ("exams", "edit")

    @extend_schema(
        tags=TAG, summary="Remind teachers who haven't submitted", request=None, parameters=[TERM]
    )
    def post(self, request):
        term = term_for(request.query_params.get("term") or request.data.get("term"))
        return Response(
            approval.remind(self.school, term, account=self.account, request=request._request)
        )


# --- report cards -------------------------------------------------------------------------------


def _student(view, student_id) -> Student:
    found = scope.students_for(view.account).filter(public_id=student_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that student.")
    return found


class ReportCardListView(SchoolViewMixin, APIView):
    permission_required = ("report_cards", "view")

    @extend_schema(
        tags=TAG,
        summary="A class's report cards",
        parameters=[OpenApiParameter("school_class", required=True), TERM],
    )
    def get(self, request):
        school_class = (
            SchoolClass.objects.select_related("level")
            .filter(public_id=request.query_params.get("school_class"))
            .first()
        )
        if school_class is None:
            raise NotFoundError("We couldn’t find that class.")
        _led_class(self, school_class)
        term = term_for(request.query_params.get("term"))
        data = reports.class_list(term, school_class)
        return Response(
            {
                "school_class": s.ref(school_class, school_class.name),
                "term": {"id": str(term.public_id), "name": term.name},
                "class_average": data["class_average"],
                "remarks_done": data["remarks_done"],
                "students": len(data["rows"]),
                "published": data["published"],
                "all_approved": data["all_approved"],
                "not_approved": data["not_approved"],
                "results": [
                    {
                        "student": {
                            "id": str(r["student"].public_id),
                            "full_name": r["student"].short_name,
                            "admission_number": r["student"].admission_number,
                        },
                        "status": r["status"],
                        "remark_done": r["remark_done"],
                        "average": r["average"],
                        "position": r["position"],
                    }
                    for r in data["rows"]
                ],
            }
        )


class MyReportCardsView(SchoolViewMixin, APIView):
    """Parents and students: their published report cards."""

    permission_required = ("report_cards", "view")

    @extend_schema(tags=TAG, summary="My children's report cards")
    def get(self, request):
        return Response(
            {
                "results": [
                    {
                        "student": {
                            "id": str(c.student.public_id),
                            "full_name": c.student.short_name,
                        },
                        "term": {
                            "id": str(c.term.public_id),
                            "name": c.term.name,
                            "year": c.term.year.name,
                        },
                        "school_class": c.school_class.name,
                        "published_at": c.published_at,
                    }
                    for c in reports.published_for(self.account)
                ]
            }
        )


def _card_target(view, student_id, term_id):
    student = _student(view, student_id)
    term = term_for(term_id)
    if not reports.visible(view.account, student, term):
        raise NotFoundError("This report card isn’t published yet.")
    return student, term


class ReportCardView(SchoolViewMixin, APIView):
    permission_required = {"GET": ("report_cards", "view"), "PATCH": ("report_cards", "edit")}

    def _get(self, student_id, term_id):
        return _card_target(self, student_id, term_id)

    @extend_schema(tags=TAG, summary="A report card (06/08)", parameters=[TERM])
    def get(self, request, student_id):
        student, term = self._get(student_id, request.query_params.get("term"))
        return Response(s.card_data(reports.card(term, student)))

    @extend_schema(
        tags=TAG,
        summary="Remarks, conduct, interests, promotion",
        request=s.ReportCardInputSerializer,
    )
    def patch(self, request, student_id):
        student, term = self._get(student_id, request.query_params.get("term"))
        values = _query(s.ReportCardInputSerializer, request.data)
        reports.update(term, student, values, account=self.account, request=request._request)
        return Response(s.card_data(reports.card(term, student)))


def _pdf_response(content: bytes, name: str) -> HttpResponse:
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
    return response


class ReportCardPdfView(SchoolViewMixin, APIView):
    permission_required = ("report_cards", "view")

    @extend_schema(
        tags=TAG,
        summary="Download PDF (one student)",
        parameters=[TERM],
        responses={(200, "application/pdf"): bytes},
    )
    def get(self, request, student_id):
        student, term = _card_target(self, student_id, request.query_params.get("term"))
        content = pdf.render([reports.card(term, student)])
        name = f"report-{student.admission_number}-{term.name}".replace(" ", "-").lower()
        return _pdf_response(content, name)


class ClassPdfView(SchoolViewMixin, APIView):
    permission_required = ("report_cards", "view")

    @extend_schema(
        tags=TAG,
        summary="Print the class's report cards (one PDF)",
        parameters=[OpenApiParameter("school_class", required=True), TERM],
        responses={(200, "application/pdf"): bytes},
    )
    def get(self, request):
        school_class = (
            SchoolClass.objects.select_related("level", "class_teacher__user")
            .filter(public_id=request.query_params.get("school_class"))
            .first()
        )
        if school_class is None:
            raise NotFoundError("We couldn’t find that class.")
        _led_class(self, school_class)
        term = term_for(request.query_params.get("term"))
        results = reports.class_results(term, school_class)
        cards = [reports.card(term, student, results=results) for student in results["students"]]
        if not cards:
            raise ApiError("This class has no students.", code="empty_class")
        name = f"report-cards-{school_class.name}-{term.name}".replace(" ", "-").lower()
        return _pdf_response(pdf.render(cards), name)


class PublishView(SchoolViewMixin, APIView):
    permission_required = ("report_cards", "edit")

    @extend_schema(tags=TAG, summary="Publish to parents", request=s.PublishSerializer)
    def post(self, request):
        values = _query(s.PublishSerializer, request.data)
        term = term_for(values.get("term"))
        return Response(
            reports.publish(
                self.school,
                term,
                values["school_class"],
                notify=values["notify"],
                account=self.account,
                request=request._request,
            )
        )


class UnpublishView(SchoolViewMixin, APIView):
    permission_required = ("report_cards", "edit")

    @extend_schema(tags=TAG, summary="Unpublish (to correct results)", request=s.PublishSerializer)
    def post(self, request):
        values = _query(s.PublishSerializer, request.data)
        term = term_for(values.get("term"))
        count = reports.unpublish(
            term, values["school_class"], account=self.account, request=request._request
        )
        return Response({"unpublished": count})
