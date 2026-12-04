"""The gradebook (screen 06/07): one class, one subject, one term. Teachers enter raw scores;
the totals, grades and remarks come from the class's grading scale."""

import re

from django.http import HttpResponse
from django.utils import timezone

from apps.academics.models import SchoolClass, Subject, Term
from apps.academics.services.terms import ensure_open
from apps.audit.services import record_event
from apps.core.csvexport import csv_rows
from apps.core.errors import ApiError, Conflict
from apps.people import spreadsheets
from apps.tenancy.context import atomic

from .. import rules
from ..models import GradeSheet, Score
from . import common

EDITABLE = (GradeSheet.Status.DRAFT, GradeSheet.Status.RETURNED)


def sheet_for(term: Term, school_class: SchoolClass, subject: Subject) -> GradeSheet:
    sheet = GradeSheet.objects.filter(term=term, school_class=school_class, subject=subject).first()
    if sheet is None:
        sheet, _ = GradeSheet.objects.get_or_create(
            term=term, school_class=school_class, subject=subject
        )
    return sheet


def build(
    term: Term, school_class: SchoolClass, subject: Subject, *, sheet: GradeSheet | None = None
) -> dict:
    """Everything the gradebook screen shows, worked out."""
    assignment = common.takes(school_class, subject)
    scale = common.scale_for(school_class)
    grade_bands = common.bands(scale)
    columns = common.assessments(term, school_class, subject)
    counted = common.counted(columns)
    shares = rules.shares(
        counted, class_weight=scale.class_score_weight, exam_weight=scale.exam_weight
    )
    pupils = common.students(term, school_class)
    sheet = (
        sheet
        or GradeSheet.objects.filter(term=term, school_class=school_class, subject=subject).first()
    )
    remarks = sheet.remarks if sheet else {}
    entries: dict[int, dict[int, rules.Entry]] = {}
    for score in Score.objects.filter(assessment__in=columns, subject=subject, student__in=pupils):
        entries.setdefault(score.student_id, {})[score.assessment_id] = rules.Entry(
            common.number(score.value), score.mark
        )

    rows, checks, totals = [], [], []
    by_id = {a.pk: a for a in columns}
    for student in pupils:
        mine = entries.get(student.pk, {})
        result = rules.subject_total(
            counted, mine, class_weight=scale.class_score_weight, exam_weight=scale.exam_weight
        )
        total = rules.rounded(result.total, scale.rounding)
        band = (
            rules.band_for(result.total, grade_bands, scale.rounding)
            if (result.total is not None)
            else None
        )
        over = [
            a
            for a in columns
            if a.component != rules.NONE
            and mine.get(a.pk, rules.Entry()).value is not None
            and mine[a.pk].value > float(a.max_score)
        ]
        for a in columns:
            if a.component == rules.NONE:
                continue
            entry = mine.get(a.pk, rules.Entry())
            checks.append((student.short_name, a.name, entry.value, entry.mark, float(a.max_score)))
        own_remark = remarks.get(str(student.public_id), "")
        if over:
            remark = "Check score"
        elif result.total is None:
            remark = "Incomplete"
        else:
            remark = own_remark or (band.remark if band else "")
        rows.append(
            {
                "student": student,
                "scores": {
                    str(by_id[k].public_id): {"value": v.value, "mark": v.mark}
                    for k, v in mine.items()
                    if k in by_id
                },
                "class_part": result.class_part,
                "exam_part": result.exam_part,
                "total": total,
                "grade": band.grade if band else None,
                "remark": remark,
                "own_remark": own_remark,
                "missing": len(result.missing),
                "over_max": [str(a.public_id) for a in over],
            }
        )
        if total is not None:
            totals.append(total)
    problems = rules.sheet_problems(checks)
    return {
        "term": term,
        "school_class": school_class,
        "subject": subject,
        "teacher": assignment.teacher,
        "scale": scale,
        "columns": [{"assessment": a, "share": round(shares[a.pk], 2)} for a in columns],
        "rows": rows,
        "summary": {
            "students": len(pupils),
            "scored": len(totals),
            "average": round(sum(totals) / len(totals), 1) if totals else None,
            "highest": max(totals) if totals else None,
            "lowest": min(totals) if totals else None,
        },
        "problems": {
            "over_max": sum(1 for p in problems if p.kind == "over_max"),
            "missing": sum(1 for p in problems if p.kind == "missing"),
            "sentence": rules.problems_sentence(problems),
        },
        "sheet": sheet,
    }


def _editable(sheet: GradeSheet) -> None:
    ensure_open(sheet.term)
    if sheet.status not in EDITABLE:
        message = (
            "These results are waiting for approval."
            if sheet.status == GradeSheet.Status.SUBMITTED
            else "These results are approved and locked."
        )
        raise Conflict(
            message + " Ask the head teacher to send them back to make changes.",
            code="sheet_locked",
        )


def _cell(value, mark: str) -> tuple:
    """A score cell, comparable whichever side it came from."""
    return (None, mark) if mark else (common.decimal(value), "")


def save(
    term,
    school_class,
    subject,
    *,
    scores: list[dict],
    remarks: dict[str, str],
    account,
    conflicts: list | None = None,
) -> GradeSheet:
    """Save draft (the gradebook autosaves). scores: [{student, assessment, value, mark}].

    Offline sync: a score with base_value/base_mark is saved only if the cell still holds
    that (or already holds the new value); otherwise it's left alone and added to
    `conflicts` (the list passed in) for the person to choose."""
    common.takes(school_class, subject)
    columns = {a.pk: a for a in common.assessments(term, school_class, subject)}
    pupils = {s.pk: s for s in common.students(term, school_class)}
    with atomic():
        sheet = sheet_for(term, school_class, subject)
        sheet = GradeSheet.objects.select_for_update().get(pk=sheet.pk)
        _editable(sheet)
        checked = [i for i in scores if "base_mark" in i or "base_value" in i]
        now = (
            {
                (row.assessment_id, row.student_id): row
                for row in Score.objects.select_related("entered_by").filter(
                    subject=subject,
                    assessment_id__in=[i["assessment"].pk for i in checked],
                    student_id__in=[i["student"].pk for i in checked],
                )
            }
            if checked
            else {}
        )
        for item in scores:
            assessment, student = item["assessment"], item["student"]
            if assessment.pk not in columns:
                raise ApiError(
                    f"{assessment.name} isn’t part of this gradebook.", code="wrong_assessment"
                )
            if student.pk not in pupils:
                raise ApiError(
                    f"{student.short_name} isn’t in {school_class.name}.", code="not_in_class"
                )
            value, mark = item.get("value"), item.get("mark", "")
            if value is not None and value < 0:
                raise ApiError("Scores can’t be negative.", code="invalid_score")
            if mark:
                value = None
            if "base_mark" in item or "base_value" in item:
                row = now.get((assessment.pk, student.pk))
                there = _cell(row.value, row.mark) if row else (None, "")
                base = _cell(item.get("base_value"), item.get("base_mark", ""))
                if there != base and there != _cell(value, mark):
                    if conflicts is not None:
                        conflicts.append(
                            {
                                "student": str(student.public_id),
                                "student_name": student.short_name,
                                "assessment": str(assessment.public_id),
                                "assessment_name": assessment.name,
                                "yours": {"value": value, "mark": mark},
                                "theirs": {
                                    "value": float(there[0]) if there[0] is not None else None,
                                    "mark": there[1],
                                },
                                "by": row.entered_by.full_name if row and row.entered_by else "",
                                "at": row.updated_at.isoformat() if row else None,
                            }
                        )
                    continue
            if value is None and not mark:
                Score.objects.filter(
                    assessment=assessment, student=student, subject=subject
                ).delete()
                continue
            Score.objects.update_or_create(
                assessment=assessment,
                student=student,
                subject=subject,
                defaults={"value": common.decimal(value), "mark": mark, "entered_by": account.user},
            )
        if remarks:
            known = {str(s.public_id) for s in pupils.values()}
            merged = dict(sheet.remarks)
            for key, text in remarks.items():
                if key not in known:
                    continue
                if text.strip():
                    merged[key] = text.strip()[:120]
                else:
                    merged.pop(key, None)
            sheet.remarks = merged
        sheet.save()
    return sheet


def submit(term, school_class, subject, *, account, request=None, school=None) -> GradeSheet:
    """ "Submit for approval". A score above the maximum must be fixed first; missing scores
    are allowed (the head sees them as a flag)."""
    data = build(term, school_class, subject)
    if data["problems"]["over_max"]:
        raise ApiError(
            data["problems"]["sentence"] + " Fix the scores above the maximum before submitting.",
            code="scores_over_max",
        )
    if not data["columns"]:
        raise ApiError("There are no assessments to submit yet.", code="nothing_to_submit")
    with atomic():
        sheet = GradeSheet.objects.select_for_update().get(
            pk=sheet_for(term, school_class, subject).pk
        )
        _editable(sheet)
        sheet.status = GradeSheet.Status.SUBMITTED
        sheet.submitted_at = timezone.now()
        sheet.submitted_by = account.user
        sheet.save()
        record_event(
            "exams.sheet_submitted",
            actor=account.user,
            target=sheet,
            summary=f"{sheet} · average {data['summary']['average']}"
            + (f" · {data['problems']['missing']} missing" if data["problems"]["missing"] else ""),
            request=request,
        )
    if school is not None:
        from apps.communication.services import notify as notifier
        from apps.notifications.events import RESULTS_SUBMITTED

        notifier.notify(
            school,
            RESULTS_SUBMITTED,
            accounts=[
                a
                for a in notifier.staff_with("exams", "edit", whole_school=True)
                if a.pk != account.pk
            ],
            title=f"{subject.name} results submitted · {school_class.name}",
            body=f"{account.user.full_name} · {term.name}",
            link="/exams/approval",
            action_label="Review",
            dedupe=f"submitted:{sheet.public_id}:{sheet.submitted_at.isoformat()}",
        )
    return sheet


# --- Excel / CSV ------------------------------------------------------------------------------

_MARK_WORDS = {
    "ab": rules.ABSENT,
    "abs": rules.ABSENT,
    "absent": rules.ABSENT,
    "ex": rules.EXEMPT,
    "exempt": rules.EXEMPT,
}
_ID_HEADERS = {"admissionnumber", "admissionno", "admno", "studentid", "id"}


def _key(text: str) -> str:
    text = re.sub(r"/\s*\d+(\.\d+)?\s*$", "", text)  # "Test 1 /10" → "Test 1"
    return re.sub(r"[^a-z0-9]", "", text.lower())


def import_file(term, school_class, subject, data: bytes, filename: str, *, account) -> dict:
    """ "Import from Excel": a row per student (admission number), a column per assessment
    (its name, "/10" optional). Cells: a number, AB (absent), EX (exempt) or empty (skip)."""
    try:
        rows = spreadsheets.read(data, filename)
    except spreadsheets.SpreadsheetError as error:
        raise ApiError(str(error), code="invalid_file", extra={"file": [str(error)]}) from error
    if len(rows) < 2:
        raise ApiError("The file has no rows under the header.", code="empty_file")
    header = [_key(h) for h in rows[0]]
    id_column = next((i for i, h in enumerate(header) if h in _ID_HEADERS), None)
    if id_column is None:
        raise ApiError(
            "Add an “Admission number” column so we know whose scores they are.",
            code="no_admission_column",
        )
    columns = {_key(a.name): a for a in common.assessments(term, school_class, subject)}
    used = {i: columns[h] for i, h in enumerate(header) if h in columns}
    unknown = [
        rows[0][i]
        for i, h in enumerate(header)
        if i != id_column
        and h
        and h not in columns
        and h not in {"name", "student", "studentname", "fullname"}
    ]
    pupils = {s.admission_number.upper(): s for s in common.students(term, school_class)}
    scores, unmatched, bad = [], [], []
    for number, row in enumerate(rows[1:], start=2):
        student = pupils.get(row[id_column].strip().upper())
        if student is None:
            if row[id_column].strip():
                unmatched.append(number)
            continue
        for index, assessment in used.items():
            cell = row[index].strip()
            if not cell:
                continue
            if cell.lower() in _MARK_WORDS:
                scores.append(
                    {
                        "student": student,
                        "assessment": assessment,
                        "value": None,
                        "mark": _MARK_WORDS[cell.lower()],
                    }
                )
                continue
            try:
                value = float(cell)
            except ValueError:
                bad.append(f"Row {number}: “{cell}” isn’t a score")
                continue
            scores.append(
                {"student": student, "assessment": assessment, "value": value, "mark": ""}
            )
    if not used:
        raise ApiError(
            "None of the columns match this gradebook’s assessments.",
            code="no_matching_columns",
            extra={"unknown_columns": unknown},
        )
    save(term, school_class, subject, scores=scores, remarks={}, account=account)
    return {
        "applied": len(scores),
        "unmatched_rows": unmatched,
        "unknown_columns": unknown,
        "problems": bad[:50],
    }


def export(term, school_class, subject) -> HttpResponse:
    data = build(term, school_class, subject)
    header = (
        ["Admission number", "Student"]
        + [f"{c['assessment'].name} /{float(c['assessment'].max_score):g}" for c in data["columns"]]
        + ["Class score", "Exam", "Total", "Grade", "Remark"]
    )

    def cell(row, column):
        entry = row["scores"].get(str(column["assessment"].public_id))
        if not entry:
            return ""
        if entry["mark"]:
            return "AB" if entry["mark"] == rules.ABSENT else "EX"
        return f"{entry['value']:g}"

    lines = [
        [row["student"].admission_number, row["student"].short_name]
        + [cell(row, c) for c in data["columns"]]
        + [row["class_part"], row["exam_part"], row["total"], row["grade"], row["remark"]]
        for row in data["rows"]
    ]
    response = HttpResponse(
        "".join(csv_rows(header, lines)), content_type="text/csv; charset=utf-8"
    )
    name = f"{school_class.name}-{subject.code}-{term.name}".replace(" ", "-").lower()
    response["Content-Disposition"] = f'attachment; filename="gradebook-{name}.csv"'
    return response
