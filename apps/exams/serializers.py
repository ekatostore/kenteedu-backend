from rest_framework import serializers

from apps.academics.models import GradeLevel, SchoolClass, Subject
from apps.access.serializers import initials
from apps.people.models import Staff, Student

from . import rules
from .models import Assessment, ExamPaper, ReportCard, ReportSettings


class PublicId(serializers.SlugRelatedField):
    def __init__(self, queryset, **kwargs):
        super().__init__(slug_field="public_id", queryset=queryset, **kwargs)


def ref(obj, name=None) -> dict | None:
    if obj is None:
        return None
    return {"id": str(obj.public_id), "name": name if name is not None else str(obj)}


def number(value):
    return None if value is None else float(value)


# --- assessments --------------------------------------------------------------------------------


def assessment_data(row: dict, *, account=None) -> dict:
    """`can_change`: admins change any assessment; a teacher only the ones they set."""
    a = row["assessment"]
    can_change = account is None or (
        account.role.data_scope == "all" or a.created_by_id == account.user_id
    )
    return {
        "id": str(a.public_id),
        "name": a.name,
        "kind": a.kind,
        "kind_label": rules.KINDS.get(a.kind, a.kind),
        "component": a.component,
        "component_label": rules.COMPONENTS[a.component],
        "max_score": number(a.max_score),
        "weight": number(a.weight),
        "subject": ref(a.subject, a.subject.name) if a.subject_id else None,
        "classes": [ref(c, c.name) for c in row["classes"]],
        "classes_label": row["classes_label"],
        "starts_on": a.starts_on,
        "ends_on": a.ends_on,
        "progress": row["progress"],
        "status": row["status"],
        "status_label": row["status_label"],
        "timetable_published_at": a.timetable_published_at,
        "can_change": can_change,
    }


class AssessmentInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80)
    kind = serializers.ChoiceField(list(rules.KINDS), default="exam")
    component = serializers.ChoiceField(list(rules.COMPONENTS), default=rules.EXAM)
    max_score = serializers.DecimalField(
        max_digits=6, decimal_places=2, min_value=1, max_value=1000, default=100
    )
    weight = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False, allow_null=True
    )
    subject = PublicId(Subject.objects.all(), required=False, allow_null=True)
    classes = serializers.ListField(child=PublicId(SchoolClass.objects.all()), required=False)
    levels = serializers.ListField(
        child=PublicId(GradeLevel.objects.all()),
        required=False,
        help_text='All classes of these levels ("All JHS").',
    )
    starts_on = serializers.DateField(required=False, allow_null=True)
    ends_on = serializers.DateField(required=False, allow_null=True)
    status = serializers.ChoiceField(Assessment.Status.choices, default="open")
    term = serializers.UUIDField(required=False, help_text="Default: the current term.")


class AssessmentUpdateSerializer(AssessmentInputSerializer):
    name = serializers.CharField(max_length=80, required=False)
    kind = serializers.ChoiceField(list(rules.KINDS), required=False)
    component = serializers.ChoiceField(list(rules.COMPONENTS), required=False)
    max_score = serializers.DecimalField(
        max_digits=6, decimal_places=2, min_value=1, max_value=1000, required=False
    )
    status = serializers.ChoiceField(Assessment.Status.choices, required=False)
    term = None


# --- gradebook ----------------------------------------------------------------------------------


class SheetQuerySerializer(serializers.Serializer):
    school_class = PublicId(SchoolClass.objects.all())
    subject = PublicId(Subject.objects.all())
    term = serializers.UUIDField(required=False)


class ScoreInputSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all())
    assessment = PublicId(Assessment.objects.all())
    value = serializers.FloatField(allow_null=True, required=False, min_value=0)
    mark = serializers.ChoiceField(["", *rules.MARKS], default="", allow_blank=True)
    # Offline sync (P1): the cell as the app last saw it. If someone else has changed it since,
    # this cell isn't saved and comes back in "conflicts". Leave both out to just save.
    base_value = serializers.FloatField(allow_null=True, required=False, min_value=0)
    base_mark = serializers.ChoiceField(["", *rules.MARKS], required=False, allow_blank=True)


class SaveSheetSerializer(SheetQuerySerializer):
    scores = ScoreInputSerializer(many=True, required=False, max_length=5000)
    remarks = serializers.DictField(
        child=serializers.CharField(max_length=120, allow_blank=True),
        required=False,
        help_text="student id → remark",
    )


class ImportSheetSerializer(SheetQuerySerializer):
    file = serializers.FileField()


def sheet_info(sheet) -> dict | None:
    if sheet is None:
        return {
            "id": None,
            "status": "draft",
            "status_label": "Not submitted",
            "return_note": "",
            "submitted_at": None,
            "reviewed_at": None,
        }
    return {
        "id": str(sheet.public_id),
        "status": sheet.status,
        "status_label": sheet.get_status_display(),
        "return_note": sheet.return_note,
        "submitted_at": sheet.submitted_at,
        "submitted_by": sheet.submitted_by.full_name if sheet.submitted_by else None,
        "reviewed_at": sheet.reviewed_at,
    }


def gradebook_data(data: dict, *, can_edit: bool) -> dict:
    sheet = data["sheet"]
    return {
        "term": {"id": str(data["term"].public_id), "name": data["term"].name},
        "school_class": ref(data["school_class"], data["school_class"].name),
        "subject": ref(data["subject"], data["subject"].name),
        "teacher": {"id": str(data["teacher"].public_id), "full_name": data["teacher"].full_name}
        if data["teacher"]
        else None,
        "scale": {
            "id": str(data["scale"].public_id),
            "name": data["scale"].name,
            "class_weight": data["scale"].class_score_weight,
            "exam_weight": data["scale"].exam_weight,
        },
        "columns": [
            {
                "id": str(c["assessment"].public_id),
                "name": c["assessment"].name,
                "kind": c["assessment"].kind,
                "component": c["assessment"].component,
                "max_score": number(c["assessment"].max_score),
                "share": c["share"],
            }
            for c in data["columns"]
        ],
        "rows": [
            {
                "student": {
                    "id": str(r["student"].public_id),
                    "full_name": r["student"].short_name,
                    "initials": initials(r["student"].short_name),
                    "admission_number": r["student"].admission_number,
                },
                "scores": r["scores"],
                "class_part": r["class_part"],
                "exam_part": r["exam_part"],
                "total": r["total"],
                "grade": r["grade"],
                "remark": r["remark"],
                "own_remark": r["own_remark"],
                "missing": r["missing"],
                "over_max": r["over_max"],
            }
            for r in data["rows"]
        ],
        "summary": data["summary"],
        "problems": data["problems"],
        "sheet": sheet_info(sheet),
        "can_edit": can_edit and (sheet is None or sheet.status in ("draft", "returned")),
        "marks": [{"key": k, "label": v} for k, v in rules.MARKS.items()],
    }


# --- approval -----------------------------------------------------------------------------------


class ApproveSerializer(serializers.Serializer):
    sheets = serializers.ListField(child=serializers.UUIDField(), allow_empty=False, max_length=500)


class ReturnSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=500)


def approval_row(row: dict) -> dict:
    assignment, sheet, figures = row["assignment"], row["sheet"], row["figures"]
    flags = []
    if figures:
        if figures["over_max"]:
            flags.append(
                {
                    "kind": "over_max",
                    "label": f"{figures['over_max']} score"
                    f"{'s' if figures['over_max'] != 1 else ''} over max",
                }
            )
        if figures["missing"]:
            flags.append(
                {
                    "kind": "missing",
                    "label": f"{figures['missing']} missing score"
                    f"{'s' if figures['missing'] != 1 else ''}",
                }
            )
    return {
        "sheet": sheet_info(sheet),
        "school_class": ref(assignment.school_class, assignment.school_class.name),
        "subject": ref(assignment.subject, assignment.subject.name),
        "teacher": assignment.teacher.full_name if assignment.teacher else None,
        "average": figures["average"] if figures else None,
        "flags": flags,
    }


# --- report cards -------------------------------------------------------------------------------


class ReportCardInputSerializer(serializers.Serializer):
    conduct = serializers.CharField(max_length=300, required=False, allow_blank=True)
    interests = serializers.CharField(max_length=300, required=False, allow_blank=True)
    class_teacher_remark = serializers.CharField(max_length=600, required=False, allow_blank=True)
    head_remark = serializers.CharField(max_length=600, required=False, allow_blank=True)
    promoted_to = serializers.CharField(max_length=40, required=False, allow_blank=True)


class PublishSerializer(serializers.Serializer):
    school_class = PublicId(SchoolClass.objects.all())
    term = serializers.UUIDField(required=False)
    notify = serializers.BooleanField(default=True, help_text="Text each primary guardian")


def card_data(data: dict) -> dict:
    record: ReportCard | None = data["card"]
    student = data["student"]
    return {
        "school": data["school"],
        "term": data["term"],
        "student": {
            "id": str(student.public_id),
            "full_name": student.full_name,
            "admission_number": student.admission_number,
            "house": student.house,
        },
        "school_class": ref(data["school_class"], data["school_class"].name),
        "status": data["status"],
        "published_at": record.published_at if record else None,
        "position": data["position"],
        "average": data["average"],
        "attendance": data["attendance"],
        "next_term_begins": data["next_term_begins"],
        "subjects": [
            {
                "subject": ref(s["subject"], s["subject"].name),
                "class_part": s["class_part"],
                "exam_part": s["exam_part"],
                "total": s["total"],
                "grade": s["grade"],
                "position": s["position"],
                "remark": s["remark"],
                "approved": s["approved"],
            }
            for s in data["subjects"]
        ],
        "weights": data["weights"],
        "remarks": {
            f: getattr(record, f) if record else ""
            for f in ("conduct", "interests", "class_teacher_remark", "head_remark", "promoted_to")
        },
        "signatures": data["signatures"],
        "grading_key": data["grading_key"],
        "all_approved": data["all_approved"],
    }


class ReportSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReportSettings
        fields = ["head_title", "head_name", "show_positions", "show_attendance"]


# --- exam timetable -----------------------------------------------------------------------------


class PaperInputSerializer(serializers.Serializer):
    subject = PublicId(Subject.objects.all())
    levels = serializers.ListField(child=PublicId(GradeLevel.objects.all()), allow_empty=False)
    date = serializers.DateField()
    starts_at = serializers.TimeField(input_formats=["%H:%M", "%H:%M:%S"])
    ends_at = serializers.TimeField(input_formats=["%H:%M", "%H:%M:%S"])
    venue = serializers.CharField(max_length=60, required=False, allow_blank=True)
    invigilators = serializers.ListField(child=PublicId(Staff.objects.all()), required=False)


class PaperUpdateSerializer(PaperInputSerializer):
    subject = PublicId(Subject.objects.all(), required=False)
    levels = serializers.ListField(child=PublicId(GradeLevel.objects.all()), required=False)
    date = serializers.DateField(required=False)
    starts_at = serializers.TimeField(input_formats=["%H:%M", "%H:%M:%S"], required=False)
    ends_at = serializers.TimeField(input_formats=["%H:%M", "%H:%M:%S"], required=False)


def paper_data(paper: ExamPaper) -> dict:
    return {
        "id": str(paper.public_id),
        "subject": ref(paper.subject, paper.subject.name),
        "levels": [ref(level, level.name) for level in paper.levels.all()],
        "date": paper.date,
        "starts_at": paper.starts_at.strftime("%H:%M"),
        "ends_at": paper.ends_at.strftime("%H:%M"),
        "venue": paper.venue,
        "invigilators": [
            {"id": str(s.public_id), "full_name": s.full_name, "last_name": s.last_name}
            for s in paper.invigilators.all()
        ],
    }
