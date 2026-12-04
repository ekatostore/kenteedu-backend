from django.utils import timezone
from rest_framework import serializers

from apps.academics.models import SchoolClass, Subject
from apps.exams.serializers import PublicId, ref

from . import services
from .models import LessonNote

TEXT_LIMITS = {
    "strand": 200,
    "sub_strand": 200,
    "content_standard": 4000,
    "indicators": 4000,
    "performance_indicators": 4000,
    "core_competencies": 2000,
    "key_words": 300,
    "materials": 2000,
    "references": 2000,
    "subject_notes": 20000,
}


class NoteInputSerializer(serializers.Serializer):
    week_starting = serializers.DateField(help_text="Any day of the week; stored as its Monday.")
    subject = PublicId(Subject.objects.all())
    classes = serializers.ListField(child=PublicId(SchoolClass.objects.all()), min_length=1)
    lessons = serializers.ListField(child=serializers.DictField(), required=False)

    def get_fields(self):
        fields = super().get_fields()
        for key, limit in TEXT_LIMITS.items():
            fields[key] = serializers.CharField(
                max_length=limit, required=False, allow_blank=True, trim_whitespace=False
            )
        return fields


class NoteUpdateSerializer(NoteInputSerializer):
    week_starting = serializers.DateField(required=False)
    subject = PublicId(Subject.objects.all(), required=False)
    classes = serializers.ListField(
        child=PublicId(SchoolClass.objects.all()), min_length=1, required=False
    )


class ReviewSerializer(serializers.Serializer):
    comment = serializers.CharField(max_length=1000, required=False, allow_blank=True)


class CopySerializer(serializers.Serializer):
    week_starting = serializers.DateField()


class SettingsSerializer(serializers.Serializer):
    due_weekday = serializers.IntegerField(min_value=0, max_value=6)
    reminders = serializers.BooleanField()


def week_data(term, week_starting) -> dict:
    number = services.week_number(term, week_starting)
    return {
        "starts_on": week_starting,
        "number": number,
        "label": f"Week {number} · {services.short(week_starting)}",
    }


def note_data(note: LessonNote, account, *, full: bool = False, settings=None) -> dict:
    mine = note.teacher_id == account.pk
    editable = note.status in (LessonNote.Status.DRAFT, LessonNote.Status.RETURNED)
    due_on = services.due_date(note.week_starting, settings)
    classes = list(note.classes.all())
    data = {
        "id": str(note.public_id),
        "term": ref(note.term, note.term.name),
        "week": week_data(note.term, note.week_starting),
        "due_on": due_on,
        # Not submitted and past its due day (a submitted one shows submitted_late instead).
        "overdue": editable and timezone.localdate() > due_on,
        "subject": ref(note.subject, note.subject.name),
        "classes": [ref(c, c.name) for c in classes],
        "classes_label": ", ".join(c.name for c in classes),
        "teacher": {"id": str(note.teacher.public_id), "full_name": note.teacher.user.full_name},
        "strand": note.strand,
        "sub_strand": note.sub_strand,
        "status": note.status,
        "status_label": note.get_status_display(),
        "submitted_at": note.submitted_at,
        "submitted_late": note.submitted_late,
        "reviewed_at": note.reviewed_at,
        "reviewed_by": note.reviewed_by.full_name if note.reviewed_by else None,
        "review_comment": note.review_comment,
        "lesson_count": len(note.lessons),
        "mine": mine,
        "can_edit": mine and editable,
        "can_delete": mine and note.status == LessonNote.Status.DRAFT,
        "can_review": services.can_review(account, note)
        and note.status in (LessonNote.Status.SUBMITTED, LessonNote.Status.APPROVED),
    }
    if full:
        data.update({key: getattr(note, key) for key in services.TEXT_FIELDS})
        data["lessons"] = [
            {key: lesson.get(key, "") for key in services.LESSON_KEYS} for lesson in note.lessons
        ]
        data["missing"] = services.missing_for_submit(note) if data["can_edit"] else {}
    return data
