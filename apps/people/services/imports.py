"""Import students from Excel or CSV (screen 05/07): Upload → Match columns → Review & fix →
Import. The rules live in ..importing (pure); this file reads and writes the school's data.

The import runs as a background job: a 5,000-row file is too slow for one request."""

from collections import Counter
from datetime import timedelta

from django.utils import timezone

from apps.academics.models import SchoolClass
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic, on_commit

from .. import importing, spreadsheets
from ..models import Guardian, Student, StudentImport
from . import students as student_service

KEEP_FOR = timedelta(days=30)
TEMPLATE_HEADER = [
    "First name",
    "Middle name",
    "Last name",
    "Date of birth",
    "Gender",
    "Class",
    "Admission number",
    "Guardian name",
    "Guardian phone",
    "Guardian email",
    "Relationship",
    "House",
]
TEMPLATE_EXAMPLE = [
    "Kwame",
    "",
    "Asante",
    "12/03/2015",
    "M",
    "P5 A",
    "",
    "Akosua Asante",
    "0551207781",
    "",
    "Mother",
    "",
]

# Which column a problem points at, for "Check 3 rows" beside the column.
_PROBLEM_FIELDS = {
    "Missing first or last name": ("full_name", "first_name", "last_name"),
    "Missing date of birth": ("date_of_birth",),
    "Date of birth not understood": ("date_of_birth",),
    "Date of birth looks wrong": ("date_of_birth",),
    "Gender must be M or F": ("gender",),
    "Class not found": ("class",),
    "Missing class": ("class",),
    "Class is full": ("class",),
    "Admission number already used": ("admission_number",),
    "Admission date not understood": ("admission_date",),
    "Guardian phone isn’t a Ghana number": ("guardian_phone",),
    "Missing guardian phone": ("guardian_phone",),
}


def upload(data: bytes, filename: str, *, by=None) -> StudentImport:
    try:
        rows = spreadsheets.read(data, filename)
    except spreadsheets.SpreadsheetError as error:
        raise ApiError(str(error), code="invalid_file", extra={"file": [str(error)]}) from error
    if len(rows) < 2:
        raise ApiError(
            "The file has no students under the header row.",
            code="empty_file",
            extra={"file": ["No rows under the header."]},
        )
    StudentImport.objects.filter(created_at__lt=timezone.now() - KEEP_FOR).delete()
    return StudentImport.objects.create(
        filename=filename[:200],
        rows=rows,
        mapping=importing.guess_mapping(rows[0]),
        uploaded_by=by,
    )


def _context() -> dict:
    classes = {}
    for school_class in SchoolClass.objects.select_related("level"):
        classes[importing.class_key(school_class.name)] = (school_class.pk, school_class.name)
    existing = {
        (importing.name_key(s.full_name), s.date_of_birth): s.admission_number
        for s in Student.objects.exclude(status__in=("withdrawn", "transferred")).only(
            "first_name", "middle_name", "last_name", "date_of_birth", "admission_number"
        )
    }
    numbers = set(Student.all_objects.values_list("admission_number", flat=True))
    return {"classes": classes, "existing": existing, "admission_numbers": numbers}


def _check_space(records) -> None:
    """Rows beyond a class's free places get "Class is full"."""
    year = student_service.current_year()
    if year is None:
        return
    free = {
        c.pk: c.capacity - student_service.enrolled_count(c, year)
        for c in SchoolClass.objects.filter(pk__in={r.class_id for r in records if r.class_id})
    }
    for record in records:
        if record.class_id is None or record.problems:
            continue
        if free[record.class_id] <= 0:
            record.problems.append("Class is full")
        else:
            free[record.class_id] -= 1


def check(job: StudentImport) -> list[importing.Record]:
    records = importing.check_rows(job.rows[1:], job.mapping, **_context())
    _check_space(records)
    return records


def set_mapping(job: StudentImport, mapping: list[str]) -> None:
    _editable(job)
    header = job.rows[0]
    if len(mapping) != len(header):
        raise ApiError(f"Give one choice per column ({len(header)}).", code="invalid_mapping")
    unknown = [m for m in mapping if m not in importing.FIELDS]
    if unknown:
        raise ApiError(f"“{unknown[0]}” isn’t something we can import.", code="invalid_mapping")
    chosen = [m for m in mapping if m]
    twice = [m for m, n in Counter(chosen).items() if n > 1]
    if twice:
        label = importing.FIELDS[twice[0]]
        raise ApiError(f"Only one column can be “{label}”.", code="invalid_mapping")
    job.mapping = mapping
    job.save(update_fields=["mapping", "updated_at"])


def fix(job: StudentImport, fixes: list[dict]) -> None:
    """Review & fix: [{row: 14, column: 3, value: "P5 A"}] edits the uploaded cells."""
    _editable(job)
    rows = job.rows
    for item in fixes:
        index = item["row"] - 1  # rows are numbered as in Excel (header = 1)
        if not 1 <= index < len(rows) or not 0 <= item["column"] < len(rows[0]):
            raise ApiError(f"Row {item['row']} isn’t in the file.", code="invalid_fix")
        rows[index][item["column"]] = str(item["value"])[:200]
    job.rows = rows
    job.save(update_fields=["rows", "updated_at"])


def skip_rows(job: StudentImport, row_numbers: list[int]) -> None:
    """Drop rows from the import (e.g. a confirmed duplicate)."""
    _editable(job)
    drop = {n - 1 for n in row_numbers}
    job.rows = [r for i, r in enumerate(job.rows) if i == 0 or i not in drop]
    job.save(update_fields=["rows", "updated_at"])


def _editable(job: StudentImport) -> None:
    if job.status != StudentImport.Status.UPLOADED:
        raise Conflict(
            "This import has already run. Upload the file again to start over.", code="import_done"
        )


def summary(job: StudentImport, records=None) -> dict:
    """The "Summary" card, the column statuses and "Rows to fix"."""
    records = records if records is not None else check(job)
    ready = [r for r in records if not r.problems]
    known_phones = set(
        Guardian.objects.filter(
            phone__in={r.guardian_phone for r in ready if r.guardian_phone}
        ).values_list("phone", flat=True)
    )
    new_guardians = {r.guardian_phone for r in ready if r.guardian_phone} - known_phones

    per_field: Counter = Counter()
    for record in records:
        for problem in record.problems:
            for name in _PROBLEM_FIELDS.get(problem, ()):
                per_field[name] += 1
    header = job.rows[0]
    first = job.rows[1] if len(job.rows) > 1 else []
    columns = []
    for index, name in enumerate(job.mapping):
        trouble = per_field.get(name, 0) if name else 0
        columns.append(
            {
                "index": index,
                "header": header[index],
                "example": first[index] if index < len(first) else "",
                "field": name,
                "status": "skipped" if not name else ("check" if trouble else "matched"),
                "rows_to_check": trouble,
            }
        )
    mapped = set(job.mapping)
    missing = [importing.FIELDS[f] for f in ("date_of_birth", "gender", "class") if f not in mapped]
    if not ({"full_name"} & mapped or {"first_name", "last_name"} <= mapped):
        missing.insert(0, "Name")

    def value(record, problem):
        fields = _PROBLEM_FIELDS.get(problem, ())
        if problem == "Possible duplicate" or problem.startswith("Same student"):
            return record.full_name
        for index, name in enumerate(job.mapping):
            if name in fields:
                row = job.rows[record.row - 1]
                return row[index] if index < len(row) else ""
        return ""

    to_fix = [
        {
            "row": r.row,
            "problem": r.problems[0],
            "problems": r.problems,
            "value": value(r, r.problems[0]),
            "duplicate_of": r.duplicate_of,
            "columns": [
                i for i, n in enumerate(job.mapping) if n in _PROBLEM_FIELDS.get(r.problems[0], ())
            ],
        }
        for r in records
        if r.problems
    ]
    return {
        "id": str(job.public_id),
        "filename": job.filename,
        "status": job.status,
        "rows": len(records),
        "ready": len(ready),
        "need_fix": len(to_fix),
        "new_guardians": len(new_guardians),
        "missing_columns": missing,
        "columns": columns,
        "rows_to_fix": to_fix,
        "fields": [{"key": k, "label": v} for k, v in importing.FIELDS.items()],
        "result": job.result,
    }


def start(job: StudentImport, *, school, by=None, request=None) -> StudentImport:
    """ "Import 409 students": imports the ready rows in the background."""
    _editable(job)
    student_service._year()  # fail now, not in the job, when there's no current year
    if not any(not r.problems for r in check(job)):
        raise ApiError("No rows are ready to import yet.", code="nothing_to_import")
    with atomic():
        job.status = StudentImport.Status.IMPORTING
        job.save(update_fields=["status", "updated_at"])
    from ..tasks import run_student_import

    user_id = by.pk if by is not None else None
    on_commit(lambda: run_student_import.delay(school.pk, job.pk, user_id))
    return job


def run(job: StudentImport, *, by=None) -> dict:
    """The job: every ready row becomes a student (with their guardian). Rows that went wrong
    since the review (e.g. a class filled up) are reported, not imported."""
    records = check(job)
    imported, skipped = 0, []
    for record in records:
        if record.problems:
            skipped.append({"row": record.row, "problem": record.problems[0]})
            continue
        data = {
            "first_name": record.first_name,
            "middle_name": record.middle_name,
            "last_name": record.last_name,
            "date_of_birth": record.date_of_birth,
            "gender": record.gender,
            "school_class": SchoolClass.objects.get(pk=record.class_id),
            "admission_number": record.admission_number,
            "guardians": [],
            **record.extra,
        }
        if record.admission_date:
            data["admission_date"] = record.admission_date
        if record.guardian_phone:
            data["guardians"].append(
                {
                    "new": {
                        "full_name": record.guardian_name or f"Guardian of {record.first_name}",
                        "phone": record.guardian_phone,
                        "email": record.guardian_email,
                    },
                    "relationship": record.guardian_relationship,
                    "is_primary": True,
                }
            )
        try:
            student_service.enroll(data, by=by)
            imported += 1
        except ApiError as error:
            skipped.append({"row": record.row, "problem": str(error.detail)})
    result = {"imported": imported, "skipped": skipped, "finished_at": timezone.now().isoformat()}
    with atomic():
        job.status = StudentImport.Status.IMPORTED
        job.result = result
        job.save(update_fields=["status", "result", "updated_at"])
        record_event(
            "people.students_imported",
            actor=by,
            summary=f"{imported} from {job.filename}"
            + (f" · {len(skipped)} skipped" if skipped else ""),
        )
    return result
