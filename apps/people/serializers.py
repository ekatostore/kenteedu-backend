"""People API shapes: students (05/01–03, 05/09), guardians (05/06, 05/11), staff (05/04,
05/05, 05/10), the student import (05/07)."""

from datetime import date

from rest_framework import serializers

from apps.academics.models import Department, SchoolClass, Subject
from apps.access.models import Role
from apps.access.serializers import initials
from apps.core.ghana import format_ghana_phone, to_e164_ghana_phone

from . import importing
from .models import Gender, Guardian, Staff, Student, StudentGuardian
from .services import students as student_service
from .services.exports import PORTAL_LABELS


def _ref(obj, name=None) -> dict | None:
    if obj is None:
        return None
    return {"id": str(obj.public_id), "name": name if name is not None else str(obj)}


class GhanaPhoneField(serializers.CharField):
    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not value:
            return ""
        phone = to_e164_ghana_phone(value)
        if phone is None:
            raise serializers.ValidationError("Enter a Ghana phone number, like 024 123 4567.")
        return phone

    def to_representation(self, value):
        return format_ghana_phone(value) if value else ""


class PublicIdField(serializers.SlugRelatedField):
    def __init__(self, queryset, **kwargs):
        super().__init__(slug_field="public_id", queryset=queryset, **kwargs)


# --- guardians --------------------------------------------------------------------------------


class GuardianSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    phone = GhanaPhoneField()
    initials = serializers.SerializerMethodField()
    portal = serializers.SerializerMethodField()
    children = serializers.SerializerMethodField()

    class Meta:
        model = Guardian
        fields = [
            "id",
            "full_name",
            "initials",
            "phone",
            "email",
            "occupation",
            "address",
            "portal",
            "children",
        ]

    def get_initials(self, guardian) -> str:
        return initials(guardian.full_name)

    def get_portal(self, guardian) -> dict:
        status = guardian.portal_status
        return {"status": status, "label": PORTAL_LABELS[status]}

    def get_children(self, guardian) -> list[dict]:
        visible = self.context.get("visible_students")
        return [
            {
                "id": str(link.student.public_id),
                "name": link.student.short_name,
                "relationship": link.relationship,
            }
            for link in guardian.child_links.all()
            if visible is None or link.student_id in visible
        ]


class GuardianInputSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150)
    phone = GhanaPhoneField(max_length=20)
    email = serializers.EmailField(required=False, allow_blank=True)
    occupation = serializers.CharField(max_length=80, required=False, allow_blank=True)
    address = serializers.CharField(max_length=250, required=False, allow_blank=True)

    def validate_phone(self, value):
        if not value:
            raise serializers.ValidationError("A phone number is needed for SMS and the portal.")
        return value


class GuardianUpdateSerializer(GuardianInputSerializer):
    full_name = serializers.CharField(max_length=150, required=False)
    phone = GhanaPhoneField(max_length=20, required=False)


class LinkInputSerializer(serializers.Serializer):
    """One guardian on the enrollment form, or "Add parent / guardian" (05/11)."""

    guardian = PublicIdField(Guardian.objects.all(), required=False, allow_null=True)
    new = GuardianInputSerializer(required=False)
    relationship = serializers.CharField(max_length=20, default="Guardian")
    is_primary = serializers.BooleanField(required=False)
    can_pick_up = serializers.BooleanField(default=True)
    receives_invoices = serializers.BooleanField(default=True)
    invite_to_portal = serializers.BooleanField(default=False)
    students = serializers.ListField(
        child=serializers.UUIDField(), required=False, help_text="05/11: link to these students."
    )

    def validate(self, attrs):
        if not attrs.get("guardian") and not attrs.get("new"):
            raise serializers.ValidationError("Choose a guardian or enter a new one.")
        if attrs.get("guardian") and attrs.get("new"):
            raise serializers.ValidationError("Choose a guardian or enter a new one, not both.")
        return attrs


class LinkUpdateSerializer(serializers.Serializer):
    relationship = serializers.CharField(max_length=20, required=False)
    is_primary = serializers.BooleanField(required=False)
    can_pick_up = serializers.BooleanField(required=False)
    receives_invoices = serializers.BooleanField(required=False)


class StudentGuardianSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(read_only=True)
    guardian = serializers.SerializerMethodField()

    class Meta:
        model = StudentGuardian
        fields = [
            "id",
            "guardian",
            "relationship",
            "is_primary",
            "can_pick_up",
            "receives_invoices",
        ]

    def get_guardian(self, link) -> dict:
        guardian = link.guardian
        return {
            "id": str(guardian.public_id),
            "full_name": guardian.full_name,
            "initials": initials(guardian.full_name),
            "phone": format_ghana_phone(guardian.phone),
            "email": guardian.email,
            "occupation": guardian.occupation,
            "portal": {
                "status": guardian.portal_status,
                "label": PORTAL_LABELS[guardian.portal_status],
            },
        }


# --- students ---------------------------------------------------------------------------------


def _class_of(student, year_enrollments: dict | None = None):
    if year_enrollments is not None:
        return year_enrollments.get(student.pk)
    enrollment = student_service.current_enrollment(student)
    return enrollment.school_class if enrollment else None


class StudentRowSerializer(serializers.ModelSerializer):
    """A row of the Students list."""

    def get_photo(self, student) -> str:
        from .services.photos import url

        return url("students", student)

    id = serializers.UUIDField(source="public_id", read_only=True)
    full_name = serializers.CharField(read_only=True)
    initials = serializers.SerializerMethodField()
    school_class = serializers.SerializerMethodField()
    age = serializers.SerializerMethodField()
    guardian = serializers.SerializerMethodField()
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    photo = serializers.SerializerMethodField()

    class Meta:
        model = Student
        fields = [
            "id",
            "admission_number",
            "full_name",
            "initials",
            "photo",
            "gender",
            "age",
            "school_class",
            "guardian",
            "status",
            "status_label",
        ]

    def get_initials(self, student) -> str:
        return initials(student.short_name)

    def get_school_class(self, student) -> dict | None:
        school_class = _class_of(student, self.context.get("classes"))
        return _ref(school_class, school_class.name) if school_class else None

    def get_age(self, student) -> int | None:
        return student_service.age(student.date_of_birth) if student.date_of_birth else None

    def get_guardian(self, student) -> dict | None:
        links = list(student.guardian_links.all())
        link = next((x for x in links if x.is_primary), links[0] if links else None)
        if link is None:
            return None
        return {
            "name": link.guardian.full_name,
            "phone": format_ghana_phone(link.guardian.phone),
            "relationship": link.relationship,
        }


HEALTH_FIELDS = ("blood_group", "allergies", "conditions", "doctor", "emergency_phone")


class StudentSerializer(StudentRowSerializer):
    """The profile (05/02): Overview tab, guardians, leaving details."""

    guardians = serializers.SerializerMethodField()
    health = serializers.SerializerMethodField()
    leaving = serializers.SerializerMethodField()
    has_portal = serializers.SerializerMethodField()

    class Meta(StudentRowSerializer.Meta):
        fields = [
            *StudentRowSerializer.Meta.fields,
            "first_name",
            "middle_name",
            "last_name",
            "date_of_birth",
            "nationality",
            "religion",
            "home_languages",
            "address",
            "digital_address",
            "house",
            "admission_date",
            "previous_school",
            "guardians",
            "health",
            "leaving",
            "has_portal",
            "created_at",
        ]

    def get_guardians(self, student) -> list[dict]:
        return StudentGuardianSerializer(student.guardian_links.all(), many=True).data

    def get_health(self, student) -> dict | None:
        """Only with the Health module on and health.view (otherwise null)."""
        if not self.context.get("show_health"):
            return None
        record = getattr(student, "health", None)
        return {f: getattr(record, f, "") if record else "" for f in HEALTH_FIELDS}

    def get_leaving(self, student) -> dict | None:
        if not student.left_on:
            return None
        return {
            "last_day": student.left_on,
            "reason": student.leaving_reason,
            "reason_label": student_service.LEFT_LABELS.get(student.leaving_reason, ""),
            "new_school": student.new_school,
            "note": student.leaving_note,
        }

    def get_has_portal(self, student) -> bool:
        return student.account_id is not None


class HealthInputSerializer(serializers.Serializer):
    blood_group = serializers.ChoiceField(
        ["", "A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"], required=False
    )
    allergies = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    conditions = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    doctor = serializers.CharField(required=False, allow_blank=True, max_length=300)
    emergency_phone = GhanaPhoneField(required=False, allow_blank=True, max_length=20)


def _check_birth(value: date | None) -> date | None:
    if value is None:
        return value
    years = (date.today() - value).days / 365.25
    if not 1.5 <= years <= 30:
        raise serializers.ValidationError("That date of birth doesn’t look right for a student.")
    return value


class StudentInputSerializer(serializers.Serializer):
    """New student enrollment (05/03). Saving as a draft makes a Pending student."""

    first_name = serializers.CharField(max_length=60)
    middle_name = serializers.CharField(max_length=60, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=60)
    date_of_birth = serializers.DateField()
    gender = serializers.ChoiceField(Gender.choices)
    nationality = serializers.CharField(max_length=40, required=False, allow_blank=True)
    religion = serializers.CharField(max_length=40, required=False, allow_blank=True)
    home_languages = serializers.CharField(max_length=100, required=False, allow_blank=True)
    address = serializers.CharField(max_length=250, required=False, allow_blank=True)
    digital_address = serializers.RegexField(
        r"^[A-Za-z]{2}-?\d{3,4}-?\d{3,4}$",
        required=False,
        allow_blank=True,
        error_messages={"invalid": "A GhanaPost GPS address looks like GA-123-4567."},
    )
    house = serializers.CharField(max_length=40, required=False, allow_blank=True)
    admission_number = serializers.CharField(
        max_length=30,
        required=False,
        allow_blank=True,
        help_text="Leave empty to number automatically.",
    )
    admission_date = serializers.DateField(required=False)
    previous_school = serializers.CharField(max_length=150, required=False, allow_blank=True)
    school_class = PublicIdField(SchoolClass.objects.all())
    allow_over_capacity = serializers.BooleanField(default=False)
    guardians = LinkInputSerializer(many=True, required=False)
    health = HealthInputSerializer(required=False)
    draft = serializers.BooleanField(default=False)

    def validate_date_of_birth(self, value):
        return _check_birth(value)

    def validate_digital_address(self, value):
        return value.upper()

    def validate(self, attrs):
        if not attrs.get("draft") and not attrs.get("guardians"):
            raise serializers.ValidationError(
                {"guardians": ["Add at least one parent or guardian, or save as a draft."]}
            )
        return attrs


class StudentUpdateSerializer(StudentInputSerializer):
    first_name = serializers.CharField(max_length=60, required=False)
    last_name = serializers.CharField(max_length=60, required=False)
    date_of_birth = serializers.DateField(required=False)
    gender = serializers.ChoiceField(Gender.choices, required=False)
    admission_date = serializers.DateField(required=False)
    school_class = PublicIdField(SchoolClass.objects.all(), required=False)
    status = serializers.ChoiceField(["pending", "active"], required=False)
    guardians = None
    draft = None

    def validate(self, attrs):
        return attrs


class LeaveSerializer(serializers.Serializer):
    """Transfer / withdraw student (05/09)."""

    reason = serializers.ChoiceField(list(student_service.LEAVING_REASONS))
    last_day = serializers.DateField()
    new_school = serializers.CharField(max_length=150, required=False, allow_blank=True)
    note = serializers.CharField(max_length=2000, required=False, allow_blank=True)

    def validate(self, attrs):
        if attrs["reason"] == "transfer" and not attrs.get("new_school"):
            raise serializers.ValidationError({"new_school": ["Which school are they going to?"]})
        return attrs


# --- staff ------------------------------------------------------------------------------------


class StaffRowSerializer(serializers.ModelSerializer):
    def get_photo(self, staff) -> str:
        from .services.photos import url

        return url("staff", staff)

    id = serializers.UUIDField(source="public_id", read_only=True)
    full_name = serializers.CharField(read_only=True)
    initials = serializers.SerializerMethodField()
    phone = GhanaPhoneField(read_only=True)
    department = serializers.SerializerMethodField()
    role = serializers.SerializerMethodField()
    account = serializers.SerializerMethodField()
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    staff_type_label = serializers.CharField(source="get_staff_type_display", read_only=True)
    photo = serializers.SerializerMethodField()

    class Meta:
        model = Staff
        fields = [
            "id",
            "staff_id",
            "title",
            "full_name",
            "initials",
            "photo",
            "staff_type",
            "staff_type_label",
            "department",
            "position",
            "phone",
            "email",
            "role",
            "account",
            "status",
            "status_label",
        ]

    def get_initials(self, staff) -> str:
        return initials(staff.full_name)

    def get_department(self, staff) -> dict | None:
        return _ref(staff.department, staff.department.name) if staff.department else None

    def get_role(self, staff) -> dict | None:
        if staff.account is None:
            return None
        return {"key": staff.account.role.key, "name": staff.account.role.name}

    def get_account(self, staff) -> dict | None:
        account = staff.account
        if account is None:
            return None
        return {
            "id": str(account.public_id),
            "status": account.status,
            "last_active_at": account.last_active_at,
        }


class StaffSerializer(StaffRowSerializer):
    """Staff profile (05/10)."""

    teaching = serializers.SerializerMethodField()
    class_teacher_of = serializers.SerializerMethodField()
    load = serializers.SerializerMethodField()
    permissions = serializers.SerializerMethodField()
    ghana_card_number = serializers.SerializerMethodField()
    ssnit_number = serializers.SerializerMethodField()

    class Meta(StaffRowSerializer.Meta):
        fields = [
            *StaffRowSerializer.Meta.fields,
            "first_name",
            "last_name",
            "gender",
            "date_of_birth",
            "ghana_card_number",
            "ssnit_number",
            "date_joined",
            "contract",
            "qualification",
            "left_on",
            "teaching",
            "class_teacher_of",
            "load",
            "permissions",
        ]

    def _sensitive(self) -> bool:
        return bool(self.context.get("show_sensitive"))

    def get_ghana_card_number(self, staff) -> str:
        value = staff.ghana_card_number
        if not value or self._sensitive():
            return value
        return f"{value[:4]}•••••••{value[-2:]}" if len(value) > 6 else "•••"

    def get_ssnit_number(self, staff) -> str:
        value = staff.ssnit_number
        if not value or self._sensitive():
            return value
        return f"•••••••{value[-3:]}" if len(value) > 3 else "•••"

    def get_teaching(self, staff) -> list[dict]:
        from apps.academics.services.subjects import assignments

        return [
            {
                "subject": _ref(row.subject, row.subject.name),
                "school_class": _ref(row.school_class, row.school_class.name),
                "periods_per_week": row.periods_per_week,
            }
            for row in assignments(teacher=staff)
        ]

    def get_class_teacher_of(self, staff) -> list[dict]:
        if staff.account is None:
            return []
        return [
            _ref(c, c.name)
            for c in SchoolClass.objects.select_related("level").filter(class_teacher=staff.account)
        ]

    def get_load(self, staff) -> dict:
        from apps.academics.services.subjects import teaching_load

        return teaching_load(staff)

    def get_permissions(self, staff) -> dict | None:
        account = staff.account
        if account is None:
            return None
        from apps.access import permissions as catalogue

        granted = account.granted_permissions()
        enabled = self.context.get("enabled_modules")
        return {
            "extra": account.extra_permissions,
            "removed": account.removed_permissions,
            # Role + tweaks, for the modules that are on. Shown for invited people too: it's
            # what they'll be able to do once they join.
            "effective": catalogue.effective(granted, enabled) if enabled is not None else granted,
        }


class TeachingInputSerializer(serializers.Serializer):
    subject = PublicIdField(Subject.objects.all())
    classes = serializers.ListField(
        child=PublicIdField(SchoolClass.objects.all()), allow_empty=False
    )


class StaffInputSerializer(serializers.Serializer):
    """Add staff (05/05): personal, employment, role & access, assignment."""

    title = serializers.ChoiceField(
        ["", "Mr.", "Mrs.", "Ms.", "Miss", "Dr.", "Rev.", "Prof."], required=False
    )
    first_name = serializers.CharField(max_length=60)
    last_name = serializers.CharField(max_length=60)
    gender = serializers.ChoiceField(Gender.choices, required=False, allow_blank=True)
    phone = GhanaPhoneField(max_length=20)
    email = serializers.EmailField(required=False, allow_blank=True)
    date_of_birth = serializers.DateField(required=False, allow_null=True)
    ghana_card_number = serializers.RegexField(
        r"^GHA-?\d{9}-?\d$",
        required=False,
        allow_blank=True,
        error_messages={"invalid": "A Ghana Card number looks like GHA-123456789-0."},
    )
    ssnit_number = serializers.RegexField(
        r"^[A-Za-z]\d{12}$",
        required=False,
        allow_blank=True,
        error_messages={"invalid": "An SSNIT number is a letter and 12 digits."},
    )
    staff_id = serializers.CharField(max_length=20, required=False, allow_blank=True)
    staff_type = serializers.ChoiceField(Staff.StaffType.choices, default="teaching")
    department = PublicIdField(Department.objects.all(), required=False, allow_null=True)
    position = serializers.CharField(max_length=80, required=False, allow_blank=True)
    date_joined = serializers.DateField(required=False, allow_null=True)
    contract = serializers.ChoiceField(Staff.Contract.choices, required=False)
    qualification = serializers.CharField(max_length=150, required=False, allow_blank=True)
    role = serializers.SlugRelatedField(
        slug_field="key",
        queryset=Role.objects.all(),
        required=False,
        allow_null=True,
        help_text="Give a role to invite them to sign in. Leave empty for no account.",
    )
    extra_permissions = serializers.DictField(required=False)
    removed_permissions = serializers.DictField(required=False)
    send_email = serializers.BooleanField(default=True)
    send_sms = serializers.BooleanField(default=True)
    require_two_step = serializers.BooleanField(default=False)
    class_teacher_of = serializers.ListField(
        child=PublicIdField(SchoolClass.objects.all()), required=False
    )
    teaching = TeachingInputSerializer(many=True, required=False)

    def validate_ghana_card_number(self, value):
        digits = value.upper().replace("-", "")
        return f"GHA-{digits[3:12]}-{digits[12:]}" if value else value

    def validate_ssnit_number(self, value):
        return value.upper()

    def validate_role(self, role):
        if role is not None and role.kind != "staff":
            raise serializers.ValidationError("Choose a staff role.")
        return role


class StaffUpdateSerializer(StaffInputSerializer):
    first_name = serializers.CharField(max_length=60, required=False)
    last_name = serializers.CharField(max_length=60, required=False)
    phone = GhanaPhoneField(max_length=20, required=False)
    staff_type = serializers.ChoiceField(Staff.StaffType.choices, required=False)
    role = None
    staff_id = None
    send_email = None
    send_sms = None
    require_two_step = None


class StaffStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(Staff.Status.choices)


class AccountForStaffSerializer(serializers.Serializer):
    """Invite an existing staff record to sign in ("Create account")."""

    role = serializers.SlugRelatedField(slug_field="key", queryset=Role.objects.all())
    send_email = serializers.BooleanField(default=True)
    send_sms = serializers.BooleanField(default=True)
    require_two_step = serializers.BooleanField(default=False)


# --- subjects ---------------------------------------------------------------------------------


class SubjectSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="public_id", read_only=True)
    department = serializers.SerializerMethodField()
    levels = serializers.SerializerMethodField()
    classes = serializers.IntegerField(read_only=True, default=0)
    unassigned = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Subject
        fields = [
            "id",
            "code",
            "name",
            "department",
            "kind",
            "periods_per_week",
            "levels",
            "classes",
            "unassigned",
        ]

    def get_department(self, subject) -> dict | None:
        return _ref(subject.department, subject.department.name) if subject.department else None

    def get_levels(self, subject) -> list[dict]:
        return [_ref(level, level.name) for level in subject.levels.all()]


class SubjectInputSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=10)
    name = serializers.CharField(max_length=80)
    department = PublicIdField(Department.objects.all(), required=False, allow_null=True)
    kind = serializers.ChoiceField(Subject.Kind.choices, default="core")
    periods_per_week = serializers.IntegerField(min_value=0, max_value=20, default=4)
    levels = serializers.ListField(child=serializers.UUIDField(), required=False)

    def validate_levels(self, value):
        from apps.academics.models import GradeLevel

        levels = list(GradeLevel.objects.filter(public_id__in=value))
        if len(levels) != len(set(value)):
            raise serializers.ValidationError("One of those grade levels doesn’t exist.")
        return levels


class SubjectUpdateSerializer(SubjectInputSerializer):
    code = serializers.CharField(max_length=10, required=False)
    name = serializers.CharField(max_length=80, required=False)
    kind = serializers.ChoiceField(Subject.Kind.choices, required=False)
    periods_per_week = serializers.IntegerField(min_value=0, max_value=20, required=False)


class AssignmentSerializer(serializers.Serializer):
    id = serializers.IntegerField(source="pk")
    school_class = serializers.SerializerMethodField()
    subject = serializers.SerializerMethodField()
    teacher = serializers.SerializerMethodField()
    periods_per_week = serializers.IntegerField()

    def get_school_class(self, row) -> dict:
        return _ref(row.school_class, row.school_class.name)

    def get_subject(self, row) -> dict:
        return {
            "id": str(row.subject.public_id),
            "name": row.subject.name,
            "code": row.subject.code,
        }

    def get_teacher(self, row) -> dict | None:
        teacher = row.teacher
        if teacher is None:
            return None
        return {
            "id": str(teacher.public_id),
            "full_name": teacher.full_name,
            "initials": initials(teacher.full_name),
            "status": teacher.status,
        }


class AssignmentInputSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    teacher = PublicIdField(Staff.objects.exclude(status="former"), allow_null=True)
    periods_per_week = serializers.IntegerField(min_value=0, max_value=20, required=False)


# --- import -----------------------------------------------------------------------------------


class ImportUploadSerializer(serializers.Serializer):
    file = serializers.FileField()


class ImportMappingSerializer(serializers.Serializer):
    mapping = serializers.ListField(
        child=serializers.ChoiceField(list(importing.FIELDS), allow_blank=True)
    )


class ImportFixSerializer(serializers.Serializer):
    row = serializers.IntegerField(min_value=2)
    column = serializers.IntegerField(min_value=0)
    value = serializers.CharField(allow_blank=True, max_length=200)


class ImportFixesSerializer(serializers.Serializer):
    fixes = ImportFixSerializer(many=True, required=False)
    skip_rows = serializers.ListField(child=serializers.IntegerField(min_value=2), required=False)
