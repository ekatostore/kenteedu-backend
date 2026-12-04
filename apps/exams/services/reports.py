"""Report cards (screen 06/08): the class's results worked out from the gradebooks, each
student's card, the class teacher's words, and publishing to parents."""

from django.db.models import Count, Q
from django.utils import timezone

from apps.academics.models import ClassSubject, SchoolClass, Term
from apps.academics.services.terms import ensure_open
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict, NotFoundError
from apps.core.ghana import format_ghana_phone
from apps.people.models import Enrollment, Student
from apps.tenancy.context import atomic, on_commit

from .. import rules
from ..models import GradeSheet, ReportCard, ReportSettings
from . import approval, common, gradebook

CARD_FIELDS = ("conduct", "interests", "class_teacher_remark", "head_remark", "promoted_to")


def class_of(student: Student, term: Term) -> SchoolClass:
    enrollment = (
        Enrollment.objects.select_related(
            "school_class__level", "school_class__class_teacher__user"
        )
        .filter(student=student, year=term.year)
        .first()
    )
    if enrollment is None:
        raise NotFoundError(f"{student.short_name} wasn’t in a class in {term.year.name}.")
    return enrollment.school_class


def class_results(term: Term, school_class: SchoolClass) -> dict:
    """Every student's subjects, totals, grades and positions; the overall average and
    position. Built from the gradebooks (approved or not: the sheet status says which)."""
    subjects = [
        a.subject
        for a in ClassSubject.objects.select_related("subject")
        .filter(school_class=school_class, subject__deleted_at__isnull=True)
        .order_by("subject_id")
    ]
    statuses = dict(
        GradeSheet.objects.filter(term=term, school_class=school_class).values_list(
            "subject_id", "status"
        )
    )
    per_student: dict[int, list] = {}
    pupils: list[Student] = []
    for subject in subjects:
        data = gradebook.build(term, school_class, subject)
        pupils = pupils or [row["student"] for row in data["rows"]]
        places = rules.positions({row["student"].pk: row["total"] for row in data["rows"]})
        for row in data["rows"]:
            per_student.setdefault(row["student"].pk, []).append(
                {
                    "subject": subject,
                    "class_part": rules.rounded(row["class_part"], data["scale"].rounding),
                    "exam_part": rules.rounded(row["exam_part"], data["scale"].rounding),
                    "total": row["total"],
                    "grade": row["grade"],
                    "position": places.get(row["student"].pk),
                    "remark": row["remark"],
                    "approved": statuses.get(subject.pk) == GradeSheet.Status.APPROVED,
                }
            )
    if not pupils:
        pupils = common.students(term, school_class)
    averages = {}
    for student in pupils:
        totals = [s["total"] for s in per_student.get(student.pk, []) if s["total"] is not None]
        averages[student.pk] = round(sum(totals) / len(totals), 1) if totals else None
    places = rules.positions(averages)
    known = [v for v in averages.values() if v is not None]
    return {
        "students": pupils,
        "subjects": per_student,
        "averages": averages,
        "positions": places,
        "class_average": round(sum(known) / len(known), 1) if known else None,
        "subject_list": subjects,
        "statuses": statuses,
    }


def _attendance(student: Student, term: Term) -> dict | None:
    from apps.attendance.models import Mark

    rows = dict(
        Mark.objects.filter(
            student=student,
            register__term=term,
            register__status="submitted",
            register__session="morning",
            register__deleted_at__isnull=True,
        )
        .values_list("status")
        .annotate(n=Count("id"))
    )
    days = sum(rows.values())
    if not days:
        return None
    present = rows.get("present", 0) + rows.get("late", 0) + rows.get("excused", 0)
    return {"present": present, "days": days, "label": f"{present} of {days} days"}


def _next_term(term: Term):
    later = Term.objects.filter(year=term.year, number__gt=term.number).order_by("number").first()
    if later is None:
        later = Term.objects.filter(starts_on__gt=term.ends_on).order_by("starts_on").first()
    return later


def card(term: Term, student: Student, *, results: dict | None = None) -> dict:
    """One report card, as screen 06/08 shows it (also what the PDF draws)."""
    from apps.school.models import SchoolProfile

    school_class = class_of(student, term)
    results = results or class_results(term, school_class)
    record = ReportCard.objects.filter(term=term, student=student).first()
    settings_ = ReportSettings.load()
    profile = SchoolProfile.objects.filter(pk=1).first()
    scale = common.scale_for(school_class)
    later = _next_term(term)
    count = len(results["students"])
    position = results["positions"].get(student.pk)
    teacher = school_class.class_teacher
    address = ", ".join(p for p in (profile.street_address, profile.city) if p) if profile else ""
    return {
        "school": {
            "name": profile.name if profile else "",
            "address": address,
            "phone": format_ghana_phone(profile.phone) if profile and profile.phone else "",
            "motto": profile.motto if profile else "",
            "primary_colour": profile.primary_colour if profile else "#123B2A",
            "accent_colour": profile.accent_colour if profile else "#E3A72F",
            "footer": profile.report_footer if profile else "",
        },
        "term": {"id": str(term.public_id), "name": term.name, "year": term.year.name},
        "student": student,
        "school_class": school_class,
        "card": record,
        "status": record.status if record else ReportCard.Status.DRAFT,
        "position": f"{position} of {count}" if position and settings_.show_positions else None,
        "average": results["averages"].get(student.pk),
        "attendance": _attendance(student, term) if settings_.show_attendance else None,
        "next_term_begins": later.starts_on if later else None,
        "subjects": [
            {**s, "position": s["position"] if settings_.show_positions else None}
            for s in results["subjects"].get(student.pk, [])
        ],
        "weights": {"class": scale.class_score_weight, "exam": scale.exam_weight},
        "grading_key": [
            {"grade": b.grade, "low": b.low, "high": b.high, "interpretation": b.interpretation}
            for b in common.bands(scale)
        ],
        "signatures": {
            "class_teacher": teacher.user.full_name if teacher else "",
            "head_title": settings_.head_title,
            "head_name": settings_.head_name,
        },
        "all_approved": all(s["approved"] for s in results["subjects"].get(student.pk, []))
        and bool(results["subjects"].get(student.pk)),
    }


def class_list(term: Term, school_class: SchoolClass) -> dict:
    results = class_results(term, school_class)
    records = {
        r.student_id: r for r in ReportCard.objects.filter(term=term, school_class=school_class)
    }
    ready, missing = approval.class_is_approved(term, school_class)
    rows = []
    for student in results["students"]:
        record = records.get(student.pk)
        rows.append(
            {
                "student": student,
                "status": record.status if record else ReportCard.Status.DRAFT,
                "remark_done": bool(record and record.class_teacher_remark.strip()),
                "average": results["averages"].get(student.pk),
                "position": results["positions"].get(student.pk),
            }
        )
    return {
        "rows": rows,
        "class_average": results["class_average"],
        "remarks_done": sum(1 for r in rows if r["remark_done"]),
        "all_approved": ready,
        "not_approved": missing,
        "published": sum(1 for r in rows if r["status"] == ReportCard.Status.PUBLISHED),
    }


def update(term: Term, student: Student, data: dict, *, account, request=None) -> ReportCard:
    """The class teacher's words. The head's remark needs a whole-school data scope."""
    ensure_open(term)
    school_class = class_of(student, term)
    if not (common.whole_school(account) or common.leads(account, school_class)):
        raise ApiError(
            "Only the class teacher (or an admin) can write on report cards.",
            code="permission_denied",
            status=403,
        )
    if "head_remark" in data and not common.whole_school(account):
        raise ApiError(
            "Only the head teacher can write the head’s remark.",
            code="permission_denied",
            status=403,
        )
    with atomic():
        record, _ = ReportCard.objects.get_or_create(
            term=term, student=student, defaults={"school_class": school_class}
        )
        if record.status == ReportCard.Status.PUBLISHED:
            raise Conflict(
                "This report card is published. Unpublish the class’s cards to change it.",
                code="card_published",
            )
        for field in CARD_FIELDS:
            if field in data:
                setattr(record, field, data[field].strip())
        record.save()
    return record


def publish(
    school, term: Term, school_class: SchoolClass, *, notify: bool, account, request=None
) -> dict:
    """ "Publish to parents": every subject must be approved. Guardians can be texted."""
    approval.check_approver(account)
    ready, missing = approval.class_is_approved(term, school_class)
    if not ready:
        raise Conflict(
            f"{len(missing)} subject{'s are' if len(missing) != 1 else ' is'} not approved yet: "
            f"{', '.join(missing[:5])}{'…' if len(missing) > 5 else ''}.",
            code="results_not_approved",
            extra={"subjects": missing},
        )
    pupils = common.students(term, school_class)
    now = timezone.now()
    texts = 0
    with atomic():
        for student in pupils:
            record, _ = ReportCard.objects.get_or_create(
                term=term, student=student, defaults={"school_class": school_class}
            )
            first_time = record.published_at is None
            record.status = ReportCard.Status.PUBLISHED
            record.school_class = school_class
            record.published_at = record.published_at or now
            record.published_by = account.user
            record.save()
            if notify and first_time:
                texts += _text_guardian(school, record, student, term)
        record_event(
            "exams.report_cards_published",
            actor=account.user,
            summary=f"{school_class.name} · {term.name} · {len(pupils)} cards"
            + (f" · {texts} SMS" if texts else ""),
            request=request,
        )
    return {"published": len(pupils), "sms_queued": texts}


def unpublish(term: Term, school_class: SchoolClass, *, account, request=None) -> int:
    approval.check_approver(account)
    with atomic():
        count = ReportCard.objects.filter(
            term=term, school_class=school_class, status=ReportCard.Status.PUBLISHED
        ).update(status=ReportCard.Status.DRAFT)
        record_event(
            "exams.report_cards_unpublished",
            actor=account.user,
            summary=f"{school_class.name} · {term.name} · {count} cards",
            request=request,
        )
    return count


def _text_guardian(school, record: ReportCard, student: Student, term: Term) -> int:
    """The "Report card ready" template: the primary guardian (their chosen channels if they
    have a portal account, else an SMS) and the student's own account. Returns SMS queued."""
    from apps.access.tasks import send_school_sms
    from apps.attendance.services import primary_guardians
    from apps.communication.services import notify as notifier
    from apps.communication.services import templates
    from apps.notifications.events import REPORT_CARD_READY

    values = {
        "student_first_name": student.first_name,
        "student_name": student.short_name,
        "class": record.school_class.name,
        "term": term.name,
    }
    sms = templates.text_for(school, "report_card_ready", "sms", values)
    app = templates.text_for(school, "report_card_ready", "app", values)
    email_text = templates.text_for(school, "report_card_ready", "email", values)
    email = (
        (templates.subject_for(school, "report_card_ready", values), email_text)
        if (email_text)
        else None
    )
    dedupe = f"report-card:{record.public_id}"
    title = app or f"{student.first_name}'s {term.name} report card is ready"
    link_to = f"/report-cards/{student.public_id}?term={term.public_id}"
    if student.account_id:
        notifier.notify(
            school,
            REPORT_CARD_READY,
            accounts=[student.account],
            title=title,
            link=link_to,
            dedupe=dedupe,
        )
    link = primary_guardians([student.pk]).get(student.pk)
    if link is None:
        return 0
    account = link.guardian.account
    if account is not None and account.status == "active":
        delivery = notifier.notify(
            school,
            REPORT_CARD_READY,
            accounts=[account],
            title=title,
            link=link_to,
            dedupe=dedupe,
            sms_text=sms,
            email=email,
        )
        return delivery.sms
    if not sms:
        return 0
    to, key = link.guardian.phone, f"report-card:{record.public_id}"
    on_commit(lambda: send_school_sms.delay(school.pk, [to], sms, "exams.report_card", key, False))
    return 1


def published_for(account, term: Term | None = None):
    """Parents and students: their published cards (newest first)."""
    from apps.people.services import scope

    queryset = ReportCard.objects.select_related(
        "term__year", "student", "school_class__level"
    ).filter(status=ReportCard.Status.PUBLISHED, student__in=scope.students_for(account))
    if term is not None:
        queryset = queryset.filter(term=term)
    return queryset.order_by("-term__starts_on", "student__first_name")


def visible(account, student: Student, term: Term) -> bool:
    """Whole-school staff see every card; a teacher, the cards of the class they're class
    teacher of; parents and students only published ones."""
    from apps.people.services import scope

    if not scope.students_for(account).filter(pk=student.pk).exists():
        return False
    if account.role.data_scope == "own_classes":  # the class teacher, not subject teachers
        return scope.leads_student(account, student)
    if account.role.data_scope in {"own_children", "self"}:
        return ReportCard.objects.filter(
            term=term, student=student, status=ReportCard.Status.PUBLISHED
        ).exists()
    return True


def my_progress(account, term: Term) -> list[dict]:
    """Teacher dashboard → "Grading progress": each assessment in each class I teach."""
    from apps.people.models import Staff

    from ..models import Score

    staff = Staff.objects.filter(account=account).first()
    if staff is None:
        return []
    rows = []
    for assignment in ClassSubject.objects.select_related("school_class__level", "subject").filter(
        teacher=staff
    ):
        size = len(common.students(term, assignment.school_class))
        for assessment in common.assessments(term, assignment.school_class, assignment.subject):
            scored = (
                Score.objects.filter(
                    assessment=assessment,
                    subject=assignment.subject,
                    student__enrollments__school_class=assignment.school_class,
                    student__enrollments__year=term.year,
                )
                .filter(Q(value__isnull=False) | ~Q(mark=""))
                .distinct()
                .count()
            )
            rows.append(
                {
                    "assessment": {
                        "id": str(assessment.public_id),
                        "name": assessment.name,
                        "date": assessment.starts_on,
                    },
                    "school_class": {
                        "id": str(assignment.school_class.public_id),
                        "name": assignment.school_class.name,
                    },
                    "subject": {
                        "id": str(assignment.subject.public_id),
                        "name": assignment.subject.name,
                    },
                    "scored": min(scored, size),
                    "students": size,
                }
            )
    return sorted(
        rows,
        key=lambda r: (
            r["assessment"]["date"] is None,
            r["assessment"]["date"] or timezone.localdate(),
        ),
    )
