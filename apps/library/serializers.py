from rest_framework import serializers

from apps.academics.models import Subject
from apps.exams.serializers import PublicId, ref
from apps.people.models import Staff, Student

from .models import MONEY, Book, Copy, Loan


class BookSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200, required=False)
    authors = serializers.CharField(max_length=200, required=False, allow_blank=True)
    isbn = serializers.CharField(max_length=20, required=False, allow_blank=True)
    publisher = serializers.CharField(max_length=120, required=False, allow_blank=True)
    year = serializers.IntegerField(min_value=1800, max_value=2100, required=False, allow_null=True)
    category = serializers.CharField(max_length=60, required=False, allow_blank=True)
    subject = PublicId(Subject.objects.all(), required=False, allow_null=True)
    shelf = serializers.CharField(max_length=40, required=False, allow_blank=True)
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True)
    # A new book: how many copies to number automatically, or the numbers on their labels.
    copies = serializers.IntegerField(min_value=0, max_value=200, required=False)
    numbers = serializers.ListField(
        child=serializers.CharField(max_length=30), required=False, max_length=200
    )
    acquired_on = serializers.DateField(required=False, allow_null=True)


class AddCopiesSerializer(serializers.Serializer):
    copies = serializers.IntegerField(min_value=0, max_value=200, required=False, default=0)
    numbers = serializers.ListField(
        child=serializers.CharField(max_length=30), required=False, max_length=200
    )
    acquired_on = serializers.DateField(required=False, allow_null=True)


class CopySerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        [Copy.Status.AVAILABLE, Copy.Status.DAMAGED, Copy.Status.LOST, Copy.Status.WITHDRAWN],
        required=False,
    )
    condition = serializers.CharField(max_length=200, required=False, allow_blank=True)


class LendSerializer(serializers.Serializer):
    student = PublicId(Student.objects.all(), required=False, allow_null=True)
    staff = PublicId(Staff.objects.all(), required=False, allow_null=True)
    numbers = serializers.ListField(
        child=serializers.CharField(max_length=30), min_length=1, max_length=10
    )
    due_on = serializers.DateField(required=False, allow_null=True)


class ReturnSerializer(serializers.Serializer):
    damaged = serializers.BooleanField(default=False)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    charge = serializers.DecimalField(**MONEY, required=False, allow_null=True)


class ReturnByNumberSerializer(ReturnSerializer):
    number = serializers.CharField(max_length=30)


class RenewSerializer(serializers.Serializer):
    due_on = serializers.DateField(required=False, allow_null=True)


class SettingsSerializer(serializers.Serializer):
    student_limit = serializers.IntegerField(min_value=0, max_value=20)
    student_days = serializers.IntegerField(min_value=1, max_value=120)
    staff_limit = serializers.IntegerField(min_value=0, max_value=50)
    staff_days = serializers.IntegerField(min_value=1, max_value=365)
    reminders = serializers.BooleanField()
    prefix = serializers.RegexField(r"^[A-Za-z0-9\-/]{0,10}$", max_length=10, allow_blank=True)


def book_data(book: Book, counts: dict, *, full: bool = False) -> dict:
    total, free = counts.get(book.pk, (0, 0))
    data = {
        "id": str(book.public_id),
        "title": book.title,
        "authors": book.authors,
        "isbn": book.isbn,
        "publisher": book.publisher,
        "year": book.year,
        "category": book.category,
        "subject": ref(book.subject, book.subject.name) if book.subject else None,
        "shelf": book.shelf,
        "notes": book.notes,
        "copies": total,
        "available": free,
    }
    if full:
        data["copy_list"] = [copy_data(c) for c in book.copies.all()]
    return data


def copy_data(copy: Copy) -> dict:
    return {
        "id": str(copy.public_id),
        "accession_number": copy.accession_number,
        "status": copy.status,
        "status_label": copy.get_status_display(),
        "condition": copy.condition,
        "acquired_on": copy.acquired_on,
    }


def loan_data(loan: Loan, *, today, classes: dict | None = None) -> dict:
    person = loan.borrower
    kind = "staff" if loan.staff_id else "student"
    school_class = (classes or {}).get(loan.student_id) if loan.student_id else None
    return {
        "id": str(loan.public_id),
        "copy": {
            "id": str(loan.copy.public_id),
            "accession_number": loan.copy.accession_number,
            "book": {"id": str(loan.copy.book.public_id), "title": loan.copy.book.title},
        },
        "borrower": {
            "kind": kind,
            "id": str(person.public_id),
            "full_name": person.full_name,
            "detail": school_class.name if school_class else ("Staff" if kind == "staff" else ""),
        },
        "borrowed_on": loan.borrowed_on,
        "due_on": loan.due_on,
        "returned_on": loan.returned_on,
        "outcome": loan.outcome,
        "outcome_label": loan.get_outcome_display(),
        "overdue": loan.outcome == Loan.Outcome.OUT and loan.due_on < today,
        "days_late": max((today - loan.due_on).days, 0) if loan.outcome == Loan.Outcome.OUT else 0,
        "renewals": loan.renewals,
        "note": loan.note,
        "charge": f"{loan.charge:.2f}" if loan.charge is not None else None,
        "charged_on_invoice": loan.charged_on_invoice,
    }
