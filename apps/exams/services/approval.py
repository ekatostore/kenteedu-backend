"""Results approval (screen 06/16). Each class × subject sheet goes Not submitted → Waiting
→ Approved (locked), or back to the teacher with a note. Approving needs the exams edit
permission and a whole-school data scope (the head teacher, an admin)."""

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from apps.academics.models import ClassSubject, Term
from apps.academics.services.terms import ensure_open
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from ..models import GradeSheet, ReportCard
from . import common, gradebook

TABS = {
    "waiting": GradeSheet.Status.SUBMITTED,
    "approved": GradeSheet.Status.APPROVED,
    "returned": GradeSheet.Status.RETURNED,
    "not_submitted": GradeSheet.Status.DRAFT,
}


def check_approver(account) -> None:
    if not common.whole_school(account):
        raise ApiError(
            "Only the head teacher or an admin can approve results.",
            code="permission_denied",
            status=403,
        )


def _rows(term: Term, account=None):
    """Every class-subject taught this year, with its sheet (or none yet); with an account,
    only the classes of the campuses in force (Multi-Campus)."""
    sheets = {
        (s.school_class_id, s.subject_id): s
        for s in GradeSheet.objects.filter(term=term).select_related("submitted_by")
    }
    assignments = ClassSubject.objects.select_related(
        "school_class__level", "subject", "teacher"
    ).filter(subject__deleted_at__isnull=True, school_class__deleted_at__isnull=True)
    if account is not None:
        from apps.campuses.services import limit_classes

        assignments = limit_classes(account, assignments, "school_class")
    for assignment in assignments:
        yield assignment, sheets.get((assignment.school_class_id, assignment.subject_id))


def overview(term: Term, *, tab: str = "waiting", q: str = "", account=None) -> dict:
    counts = {key: 0 for key in TABS}
    rows = []
    for assignment, sheet in _rows(term, account):
        status = sheet.status if sheet else GradeSheet.Status.DRAFT
        key = next(k for k, v in TABS.items() if v == status)
        counts[key] += 1
        if key != tab:
            continue
        teacher = assignment.teacher
        text = (
            f"{assignment.school_class.name} {assignment.subject.name} "
            f"{teacher.full_name if teacher else ''}".lower()
        )
        if q and q.lower() not in text:
            continue
        rows.append((assignment, sheet))
    total = sum(counts.values())
    results = []
    for assignment, sheet in sorted(
        rows,
        key=lambda r: (
            -(r[1].submitted_at.timestamp() if r[1] and r[1].submitted_at else 0),
            r[0].school_class.level.position,
            r[0].school_class.section,
        ),
    ):
        figures = None
        if sheet is not None and tab != "not_submitted":
            data = gradebook.build(term, assignment.school_class, assignment.subject, sheet=sheet)
            figures = {"average": data["summary"]["average"], **data["problems"]}
        results.append(
            {
                "sheet": sheet,
                "assignment": assignment,
                "figures": figures,
            }
        )
    return {"counts": {**counts, "total": total}, "results": results}


def _sheet(term, assignment) -> GradeSheet:
    return gradebook.sheet_for(term, assignment.school_class, assignment.subject)


def _teacher_account(sheet: GradeSheet):
    """Who hears about a review: the person who submitted the sheet, else its subject
    teacher (when they can sign in)."""
    from apps.access.models import SchoolAccount

    if sheet.submitted_by_id:
        found = (
            SchoolAccount.objects.select_related("user", "role")
            .filter(user_id=sheet.submitted_by_id)
            .first()
        )
        if found is not None:
            return found
    assignment = (
        ClassSubject.objects.select_related("teacher__account__user", "teacher__account__role")
        .filter(school_class=sheet.school_class, subject=sheet.subject)
        .first()
    )
    return assignment.teacher.account if assignment and assignment.teacher else None


def _tell_teacher(school, sheet: GradeSheet, *, account, approved: bool) -> None:
    from apps.communication.services import notify as notifier
    from apps.notifications.events import RESULTS_REVIEWED

    teacher = _teacher_account(sheet)
    if school is None or teacher is None or teacher.pk == account.pk:
        return
    where = f"{sheet.subject.name} · {sheet.school_class.name}"
    notifier.notify(
        school,
        RESULTS_REVIEWED,
        accounts=[teacher],
        title=f"Results approved · {where}" if approved else f"Results sent back · {where}",
        body=(
            f"{account.user.full_name} · {sheet.term.name}"
            if approved
            else f"{account.user.full_name}: {sheet.return_note}"
            if sheet.return_note
            else account.user.full_name
        ),
        link=(
            f"/exams/gradebook?class={sheet.school_class.public_id}"
            f"&subject={sheet.subject.public_id}&term={sheet.term.public_id}"
        ),
        action_label="Open gradebook",
        dedupe=f"reviewed:{sheet.public_id}:{sheet.reviewed_at.isoformat()}",
    )


def approve(sheets: list[GradeSheet], *, account, request=None, school=None) -> int:
    check_approver(account)
    for sheet in sheets:
        ensure_open(sheet.term)
    done = 0
    with atomic():
        for sheet in sheets:
            if sheet.status != GradeSheet.Status.SUBMITTED:
                continue
            sheet.status = GradeSheet.Status.APPROVED
            sheet.reviewed_at = timezone.now()
            sheet.reviewed_by = account.user
            sheet.return_note = ""
            sheet.save()
            done += 1
            record_event(
                "exams.sheet_approved",
                actor=account.user,
                target=sheet,
                summary=str(sheet),
                request=request,
            )
            _tell_teacher(school, sheet, account=account, approved=True)
    return done


def send_back(sheet: GradeSheet, note: str, *, account, request=None, school=None) -> GradeSheet:
    """Send back for correction (from Waiting), or reopen an approved sheet."""
    check_approver(account)
    ensure_open(sheet.term)
    if sheet.status not in (GradeSheet.Status.SUBMITTED, GradeSheet.Status.APPROVED):
        raise Conflict("Only submitted or approved results can be sent back.", code="not_submitted")
    if (
        sheet.status == GradeSheet.Status.APPROVED
        and ReportCard.objects.filter(
            term=sheet.term, school_class=sheet.school_class, status=ReportCard.Status.PUBLISHED
        ).exists()
    ):
        raise Conflict(
            f"{sheet.school_class.name}’s report cards are published. Unpublish them "
            "before changing these results.",
            code="report_cards_published",
        )
    with atomic():
        sheet.status = GradeSheet.Status.RETURNED
        sheet.return_note = note.strip()[:500]
        sheet.reviewed_at = timezone.now()
        sheet.reviewed_by = account.user
        sheet.save()
        record_event(
            "exams.sheet_returned",
            actor=account.user,
            target=sheet,
            summary=f"{sheet} · {sheet.return_note}"[:300],
            request=request,
        )
        _tell_teacher(school, sheet, account=account, approved=False)
    return sheet


def remind(school, term: Term, *, account, request=None) -> dict:
    """ "Reminder sent": one email per teacher listing their sheets not yet submitted. A
    teacher is reminded at most once a day."""
    from apps.access.services.common import queue_email, school_context, school_url

    check_approver(account)
    since = timezone.now() - timedelta(hours=20)
    due: dict[int, list] = {}
    teachers = {}
    for assignment, sheet in _rows(term):
        status = sheet.status if sheet else GradeSheet.Status.DRAFT
        if status not in (GradeSheet.Status.DRAFT, GradeSheet.Status.RETURNED):
            continue
        teacher = assignment.teacher
        if teacher is None or not (
            teacher.email or (teacher.account_id and teacher.account.user.email)
        ):
            continue
        if sheet and sheet.reminded_at and sheet.reminded_at > since:
            continue
        due.setdefault(teacher.pk, []).append(assignment)
        teachers[teacher.pk] = teacher
    sent = 0
    with atomic():
        for teacher_id, items in due.items():
            teacher = teachers[teacher_id]
            email = (teacher.account.user.email if teacher.account_id else "") or teacher.email
            queue_email(
                school,
                to=email,
                template="grades_reminder",
                context={
                    **school_context(school),
                    "full_name": teacher.full_name,
                    "term": term.name,
                    "sheets": [f"{a.school_class.name} · {a.subject.name}" for a in items],
                    "url": school_url(school, "/exams/gradebook"),
                },
                purpose="exams.reminder",
                key=f"exams:reminder:{term.public_id}:{teacher.public_id}:"
                f"{timezone.localdate().isoformat()}",
            )
            for assignment in items:
                GradeSheet.objects.filter(pk=_sheet(term, assignment).pk).update(
                    reminded_at=timezone.now()
                )
            sent += 1
        if sent:
            record_event(
                "exams.reminders_sent",
                actor=account.user,
                summary=f"{term.name}: {sent} teacher{'s' if sent != 1 else ''}",
                request=request,
            )
    return {"teachers": sent, "sheets": sum(len(v) for v in due.values())}


def class_is_approved(term: Term, school_class) -> tuple[bool, list[str]]:
    """Report cards need every subject of the class approved."""
    approved = set(
        GradeSheet.objects.filter(
            term=term, school_class=school_class, status=GradeSheet.Status.APPROVED
        ).values_list("subject_id", flat=True)
    )
    missing = [
        a.subject.name
        for a in ClassSubject.objects.select_related("subject")
        .filter(school_class=school_class, subject__deleted_at__isnull=True)
        .filter(~Q(subject_id__in=approved))
    ]
    return not missing, missing
