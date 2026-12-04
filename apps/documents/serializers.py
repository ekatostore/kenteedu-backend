from rest_framework import serializers

from apps.exams.serializers import PublicId, ref
from apps.people.models import Staff, Student

from .models import OWNERS, Document, Folder


class UploadSerializer(serializers.Serializer):
    owner = serializers.ChoiceField(OWNERS)
    student = PublicId(Student.objects.all(), required=False, allow_null=True)
    staff = PublicId(Staff.objects.all(), required=False, allow_null=True)
    folder = PublicId(Folder.objects.all(), required=False, allow_null=True)
    title = serializers.CharField(max_length=150, required=False, allow_blank=True)
    category = serializers.CharField(max_length=20, required=False, allow_blank=True)
    audience = serializers.ChoiceField(Document.Audience.values, required=False)
    shared_with_family = serializers.BooleanField(required=False, default=False)
    notes = serializers.CharField(max_length=300, required=False, allow_blank=True)
    expires_on = serializers.DateField(required=False, allow_null=True)


class UpdateSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=150, required=False)
    category = serializers.CharField(max_length=20, required=False)
    folder = PublicId(Folder.objects.all(), required=False, allow_null=True)
    audience = serializers.ChoiceField(Document.Audience.values, required=False)
    shared_with_family = serializers.BooleanField(required=False)
    notes = serializers.CharField(max_length=300, required=False, allow_blank=True)
    expires_on = serializers.DateField(required=False, allow_null=True)


class ReviewSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(["accept", "reject"])
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)


class FolderSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80)
    position = serializers.IntegerField(min_value=0, max_value=1000, required=False)


def document_data(document: Document, *, can_change: bool = False) -> dict:
    student, staff = document.student, document.staff
    return {
        "id": str(document.public_id),
        "owner": document.owner,
        "student": ref(student, student.full_name) if student else None,
        "staff": ref(staff, staff.full_name) if staff else None,
        "folder": ref(document.folder, document.folder.name) if document.folder else None,
        "title": document.title,
        "category": document.category,
        "category_label": document.category_label,
        "audience": document.audience,
        "audience_label": document.get_audience_display(),
        "shared_with_family": document.shared_with_family,
        "notes": document.notes,
        "expires_on": document.expires_on,
        "status": document.status,
        "status_label": document.get_status_display(),
        "review_note": document.review_note,
        "filename": document.filename,
        "content_type": document.content_type,
        "size": document.size,
        "uploaded_by": document.uploaded_by.full_name if document.uploaded_by else "",
        "uploaded_at": document.created_at,
        "can_change": can_change,
    }


def folder_data(folder: Folder, *, count: int = 0) -> dict:
    return {"id": str(folder.public_id), "name": folder.name, "documents": count}
