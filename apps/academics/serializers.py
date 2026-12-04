from rest_framework import serializers

from apps.access.models import SchoolAccount
from apps.campuses.models import Campus

from . import templates
from .models import AcademicYear, Department, GradeLevel, GradingScale, SchoolClass, Term


def person(account: SchoolAccount | None) -> dict | None:
    if account is None:
        return None
    from apps.access.serializers import initials

    return {
        "id": str(account.public_id),
        "full_name": account.user.full_name,
        "initials": initials(account.user.full_name),
    }


class StaffField(serializers.SlugRelatedField):
    """A staff member by their account id (or null)."""

    def __init__(self, **kwargs):
        kwargs.setdefault("slug_field", "public_id")
        kwargs.setdefault("allow_null", True)
        kwargs.setdefault("required", False)
        super().__init__(**kwargs)

    def get_queryset(self):
        return SchoolAccount.objects.select_related("user", "role").exclude(status="suspended")


# --- years and terms ----------------------------------------------------------------------------


class TermSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)

    class Meta:
        model = Term
        fields = [
            "id",
            "number",
            "name",
            "starts_on",
            "ends_on",
            "break_starts_on",
            "break_ends_on",
            "closed_at",
        ]
        read_only_fields = ["closed_at"]


class YearSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    terms = TermSerializer(many=True, read_only=True)
    structure = serializers.SerializerMethodField()
    students = serializers.SerializerMethodField()

    class Meta:
        model = AcademicYear
        fields = [
            "id",
            "name",
            "short_name",
            "starts_on",
            "ends_on",
            "status",
            "status_label",
            "structure",
            "students",
            "terms",
        ]

    def get_structure(self, year) -> str:
        count = len(year.terms.all())
        return f"{count} term{'s' if count != 1 else ''}"

    def get_students(self, year) -> int:
        from apps.people.models import Enrollment

        return (
            Enrollment.objects.filter(year=year, left_on__isnull=True)
            .values("student")
            .distinct()
            .count()
        )


class TermInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=30, required=False, allow_blank=True)
    starts_on = serializers.DateField()
    ends_on = serializers.DateField()
    break_starts_on = serializers.DateField(required=False, allow_null=True)
    break_ends_on = serializers.DateField(required=False, allow_null=True)


class YearInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=9)
    starts_on = serializers.DateField()
    ends_on = serializers.DateField()
    terms = TermInputSerializer(many=True, allow_empty=False, max_length=4)
    make_current = serializers.BooleanField(default=False)


# --- grading ------------------------------------------------------------------------------------


class BandSerializer(serializers.Serializer):
    grade = serializers.CharField(max_length=6)
    low = serializers.IntegerField(min_value=0, max_value=100)
    high = serializers.IntegerField(min_value=0, max_value=100)
    interpretation = serializers.CharField(max_length=60, required=False, allow_blank=True)
    remark = serializers.CharField(max_length=60, required=False, allow_blank=True)


class ScaleSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    bands = serializers.SerializerMethodField()
    levels = serializers.SerializerMethodField()
    rounding_label = serializers.CharField(source="get_rounding_display", read_only=True)

    class Meta:
        model = GradingScale
        fields = [
            "id",
            "name",
            "template",
            "class_score_weight",
            "exam_weight",
            "rounding",
            "rounding_label",
            "is_default",
            "bands",
            "levels",
        ]

    def get_bands(self, scale) -> list[dict]:
        return [
            {
                "grade": b.grade,
                "low": b.low,
                "high": b.high,
                "interpretation": b.interpretation,
                "remark": b.remark,
            }
            for b in scale.bands.all()
        ]

    def get_levels(self, scale) -> list[dict]:
        return [
            {"id": str(lvl.public_id), "name": lvl.name}
            for lvl in scale.levels.all()
            if lvl.deleted_at is None
        ]


class ScaleInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=60)
    template = serializers.ChoiceField(
        list(templates.GRADING_TEMPLATES), required=False, allow_blank=True
    )
    class_score_weight = serializers.IntegerField(min_value=0, max_value=100)
    exam_weight = serializers.IntegerField(min_value=0, max_value=100)
    rounding = serializers.ChoiceField(list(templates.ROUNDING), default="nearest")
    is_default = serializers.BooleanField(default=False)
    bands = BandSerializer(many=True, allow_empty=False, max_length=20)
    levels = serializers.SlugRelatedField(
        slug_field="public_id", queryset=GradeLevel.objects.all(), many=True, required=False
    )


# --- levels, classes, departments ----------------------------------------------------------------


class ClassSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    name = serializers.CharField(read_only=True)
    level = serializers.SerializerMethodField()
    class_teacher = serializers.SerializerMethodField()
    enrolled = serializers.SerializerMethodField()
    campus = serializers.SerializerMethodField()

    class Meta:
        model = SchoolClass
        fields = [
            "id",
            "name",
            "section",
            "level",
            "room",
            "capacity",
            "enrolled",
            "class_teacher",
            "campus",
        ]

    def get_campus(self, school_class) -> dict | None:
        campus = school_class.campus
        if campus is None:
            return None
        return {"id": str(campus.public_id), "name": campus.name, "code": campus.code}

    def get_level(self, school_class) -> dict:
        return {"id": str(school_class.level.public_id), "name": school_class.level.name}

    def get_class_teacher(self, school_class) -> dict | None:
        return person(school_class.class_teacher)

    def get_enrolled(self, school_class) -> int:
        if hasattr(school_class, "enrolled_count"):
            return school_class.enrolled_count
        from apps.people.services.students import current_year, enrolled_count

        year = current_year()
        return enrolled_count(school_class, year) if year is not None else 0


class LevelSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    classes = serializers.SerializerMethodField()
    group_label = serializers.SerializerMethodField()
    grading_scale = serializers.SerializerMethodField()

    class Meta:
        model = GradeLevel
        fields = [
            "id",
            "name",
            "stage",
            "group",
            "group_label",
            "position",
            "default_capacity",
            "grading_scale",
            "classes",
        ]

    def get_classes(self, level) -> list[dict]:
        return [
            {
                "id": str(c.public_id),
                "section": c.section,
                "name": c.name,
                "room": c.room,
                "capacity": c.capacity,
                "class_teacher": person(c.class_teacher),
            }
            for c in level.classes.all()
            if c.deleted_at is None
        ]

    def get_group_label(self, level) -> str:
        return templates.STAGE_GROUPS.get(level.group, level.group)

    def get_grading_scale(self, level) -> dict | None:
        scale = level.grading_scale
        if scale is None or scale.deleted_at is not None:
            return None
        return {"id": str(scale.public_id), "name": scale.name}


class LevelInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=40)
    stage = serializers.CharField(max_length=40, required=False, allow_blank=True)
    group = serializers.ChoiceField(list(templates.STAGE_GROUPS), required=False)
    default_capacity = serializers.IntegerField(min_value=1, max_value=200, required=False)
    sections = serializers.ListField(
        child=serializers.CharField(max_length=20), required=False, max_length=26
    )
    grading_scale = serializers.SlugRelatedField(
        slug_field="public_id",
        queryset=GradingScale.objects.all(),
        required=False,
        allow_null=True,
    )
    apply_capacity_to_classes = serializers.BooleanField(default=False)


class ClassInputSerializer(serializers.Serializer):
    level = serializers.SlugRelatedField(slug_field="public_id", queryset=GradeLevel.objects.all())
    section = serializers.CharField(max_length=20)
    room = serializers.CharField(max_length=40, required=False, allow_blank=True)
    capacity = serializers.IntegerField(min_value=1, max_value=200, required=False)
    class_teacher = StaffField()
    copy_from = serializers.SlugRelatedField(
        slug_field="public_id",
        queryset=SchoolClass.objects.all(),
        required=False,
        allow_null=True,
        help_text="Copy subjects and teachers from this class.",
    )
    campus = serializers.SlugRelatedField(
        slug_field="public_id",
        queryset=Campus.objects.all(),
        required=False,
        allow_null=True,
        help_text="Multi-Campus: the class's campus.",
    )


class DepartmentSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    head = serializers.SerializerMethodField()
    teachers = serializers.SerializerMethodField()
    subjects = serializers.SerializerMethodField()

    class Meta:
        model = Department
        fields = ["id", "name", "position", "head", "teachers", "subjects"]

    def get_head(self, department) -> dict | None:
        return person(department.head)

    def get_teachers(self, department) -> int:
        if hasattr(department, "staff_count"):
            return department.staff_count
        return department.staff.exclude(status="former").count()

    def get_subjects(self, department) -> int:
        if hasattr(department, "subject_count"):
            return department.subject_count
        return department.subjects.count()


class DepartmentInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=60)
    head = StaffField()
