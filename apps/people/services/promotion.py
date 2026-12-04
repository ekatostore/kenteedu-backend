"""Year-end promotion (screen 05/08): move every class's students into the new year.

Preview first (class by class, with the summary), then run it as a background job. Each
student's change is recorded, so a promotion can be undone until the new year has
attendance or results. Runs once per year (a second run needs the first undone).
"""

import logging

from django.db.models import Q
from django.utils import timezone

from apps.academics.models import AcademicYear, SchoolClass, Term
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .. import promotion_rules as rules
from ..models import Enrollment, PromotionEntry, PromotionMark, PromotionRun, Student
from . import guardians as guardian_service

logger = logging.getLogger(__name__)


def last_term(year: AcademicYear) -> Term | None:
    return year.terms.order_by("-number").first()


def _infos() -> list[rules.ClassInfo]:
    return [
        rules.ClassInfo(c.pk, c.level_id, c.level.position, c.section, c.name)
        for c in SchoolClass.objects.select_related("level").order_by("level__position", "section")
    ]


def _roster(year: AcademicYear) -> dict[int, list[Student]]:
    """{class id: its active students} for the year."""
    found: dict[int, list[Student]] = {}
    for enrollment in (
        Enrollment.objects.select_related("student")
        .filter(year=year, left_on__isnull=True, student__status=Student.Status.ACTIVE)
        .order_by("student__last_name", "student__first_name")
    ):
        found.setdefault(enrollment.school_class_id, []).append(enrollment.student)
    return found


def _averages(year: AcademicYear, class_ids) -> dict[int, float | None]:
    from apps.exams.services.reports import class_results

    term = last_term(year)
    averages: dict[int, float | None] = {}
    if term is None:
        return averages
    for school_class in SchoolClass.objects.filter(pk__in=class_ids):
        averages.update(class_results(term, school_class)["averages"])
    return averages


def _targets(chosen: dict | None) -> dict[int, int | str | None]:
    targets: dict[int, int | str | None] = dict(rules.default_targets(_infos()))
    for class_id, target in (chosen or {}).items():
        targets[int(class_id)] = target if target == rules.GRADUATE else int(target)
    return targets


def plan(
    from_year: AcademicYear,
    *,
    rule: str = "all_unless_marked",
    pass_mark=None,
    targets: dict | None = None,
    include: list[int] | None = None,
) -> dict:
    """Who goes where. targets: {class id: class id or "graduate"} overriding the defaults;
    include: the class ids to promote (default: every class with students)."""
    roster = _roster(from_year)
    chosen = _targets(targets)
    marks = dict(PromotionMark.objects.filter(year=from_year).values_list("student_id", "outcome"))
    averages = _averages(from_year, roster) if rule == "by_results" else {}
    classes = {
        c.pk: c
        for c in SchoolClass.objects.select_related("level").filter(
            pk__in=set(roster) | {t for t in chosen.values() if isinstance(t, int)}
        )
    }
    rows, moves = [], []
    for class_id in sorted(
        roster, key=lambda pk: (classes[pk].level.position, classes[pk].section)
    ):
        included = include is None or class_id in include
        target = chosen.get(class_id)
        outcomes = []
        for student in roster[class_id]:
            result = rules.outcome(
                mark=marks.get(student.pk),
                target=target,
                rule=rule,
                average=averages.get(student.pk),
                pass_mark=pass_mark,
            )
            outcomes.append(result)
            if included:
                moves.append((student, class_id, target, result))
        rows.append(
            {
                "class": classes[class_id],
                "students": len(outcomes),
                "target": target,
                "target_class": classes.get(target) if isinstance(target, int) else None,
                "included": included,
                **rules.summary(outcomes),
            }
        )
    return {
        "rows": rows,
        "moves": moves,
        "summary": rules.summary([m[3] for m in moves]),
        "problems": rules.plan_problems(
            [r["class"].pk for r in rows if r["included"]],
            chosen,
            known_classes=set(SchoolClass.objects.values_list("pk", flat=True)),
        ),
    }


def set_mark(
    student: Student, year: AcademicYear, outcome: str | None, *, note: str = "", by=None
) -> PromotionMark | None:
    if outcome is None:
        PromotionMark.objects.filter(student=student, year=year).delete()
        return None
    mark, _ = PromotionMark.objects.update_or_create(
        student=student,
        year=year,
        defaults={"outcome": outcome, "note": note, "marked_by": by},
    )
    return mark


def live_run(from_year: AcademicYear) -> PromotionRun | None:
    return PromotionRun.objects.filter(
        from_year=from_year, status__in=[PromotionRun.Status.RUNNING, PromotionRun.Status.DONE]
    ).first()


def start(
    from_year: AcademicYear, to_year: AcademicYear, data: dict, *, by=None, request=None
) -> PromotionRun:
    if to_year.pk == from_year.pk or to_year.starts_on <= from_year.starts_on:
        raise ApiError("Promote into a later academic year.", code="invalid_year")
    if to_year.status not in (AcademicYear.Status.DRAFT, AcademicYear.Status.CURRENT):
        raise ApiError(f"{to_year.name} is closed.", code="invalid_year")
    final = last_term(from_year)
    if final is None or not final.is_closed:
        raise Conflict(
            f"Close {final.name if final else 'the last term'} of {from_year.name} first: "
            "promotion runs once the year's results are final.",
            code="year_not_finished",
        )
    if live_run(from_year):
        raise Conflict(
            f"{from_year.name} has already been promoted. Undo it to run it again.",
            code="already_promoted",
        )
    planned = plan(
        from_year,
        rule=data.get("rule", "all_unless_marked"),
        pass_mark=data.get("pass_mark"),
        targets=data.get("targets"),
        include=data.get("include"),
    )
    if planned["problems"]:
        raise ApiError(
            planned["problems"][0], code="invalid_plan", extra={"problems": planned["problems"]}
        )
    run = PromotionRun.objects.create(
        from_year=from_year,
        to_year=to_year,
        rule=data.get("rule", "all_unless_marked"),
        started_by=by,
        options={
            "pass_mark": data.get("pass_mark"),
            "targets": {str(k): v for k, v in (data.get("targets") or {}).items()},
            "include": data.get("include"),
            "keep_class_teachers": bool(data.get("keep_class_teachers")),
            "notify_guardians": bool(data.get("notify_guardians", True)),
        },
        counts=planned["summary"],
    )
    record_event(
        "people.promotion_started",
        actor=by,
        target=run,
        request=request,
        summary=f"{from_year.name} → {to_year.name}: {planned['summary']['total']} students",
    )
    return run


def run(run_: PromotionRun, *, school=None) -> PromotionRun:
    """The job: enrollments in the new year, graduates and leavers, class teachers."""
    options = run_.options
    from_year, to_year = run_.from_year, run_.to_year
    planned = plan(
        from_year,
        rule=run_.rule,
        pass_mark=options.get("pass_mark"),
        targets=options.get("targets"),
        include=options.get("include"),
    )
    last_day = from_year.ends_on
    told: list[tuple[Student, str, int, int | None]] = []
    try:
        with atomic():
            already = set(
                Enrollment.objects.filter(year=to_year).values_list("student_id", flat=True)
            )
            entries = []
            for student, class_id, target, outcome in planned["moves"]:
                entry = PromotionEntry(
                    run=run_,
                    student=student,
                    from_class_id=class_id,
                    outcome=outcome,
                    previous_status=student.status,
                )
                if outcome in (rules.PROMOTE, rules.REPEAT):
                    to_class = target if outcome == rules.PROMOTE else class_id
                    entry.to_class_id = to_class
                    if student.pk not in already:
                        entry.enrollment = Enrollment.objects.create(
                            student=student,
                            year=to_year,
                            school_class_id=to_class,
                            enrolled_on=to_year.starts_on,
                        )
                else:
                    student.status = (
                        Student.Status.GRADUATED
                        if outcome == rules.GRADUATE
                        else Student.Status.WITHDRAWN
                    )
                    student.left_on = last_day
                    student.leaving_reason = (
                        "graduated" if outcome == rules.GRADUATE else "end_of_year"
                    )
                    student.save(
                        update_fields=["status", "left_on", "leaving_reason", "updated_at"]
                    )
                    Enrollment.objects.filter(
                        student=student, year=from_year, left_on__isnull=True
                    ).update(left_on=last_day)
                    if last_day <= timezone.localdate():
                        guardian_service.end_portal_access_for_leaver(student, by=run_.started_by)
                entries.append(entry)
                told.append((student, outcome, class_id, entry.to_class_id))
            PromotionEntry.objects.bulk_create(entries)
            if options.get("keep_class_teachers"):
                _move_class_teachers(run_, planned)
            run_.status = PromotionRun.Status.DONE
            run_.counts = {
                **planned["summary"],
                "already_enrolled": sum(
                    1 for e in entries if e.to_class_id and e.enrollment is None
                ),
            }
            run_.finished_at = timezone.now()
            run_.save()
            record_event(
                "people.promoted",
                actor=run_.started_by,
                target=run_,
                summary=f"{from_year.name} → {to_year.name}: "
                f"{run_.counts['promoted']} promoted, {run_.counts['repeating']} "
                f"repeating, {run_.counts['graduating']} graduating, "
                f"{run_.counts['leaving']} leaving",
            )
    except Exception as error:
        logger.exception("Promotion %s failed", run_.pk)
        PromotionRun.objects.filter(pk=run_.pk).update(
            status=PromotionRun.Status.FAILED,
            error=str(error)[:2000],
            finished_at=timezone.now(),
        )
        run_.refresh_from_db()
        return run_
    # Still inside the job's school_scope and after the commit above, so guardians are looked
    # up in this school's database. (An on_commit callback could run after the scope ends.)
    if options.get("notify_guardians") and school is not None:
        _tell_guardians(school, run_, told)
    return run_


def _move_class_teachers(run_: PromotionRun, planned: dict) -> None:
    """ "Keep class teachers with their class": each teacher follows their students up."""
    moved = {}
    sources = {r["class"].pk: r["class"] for r in planned["rows"] if r["included"]}
    for class_id, school_class in sources.items():
        target = next((r["target"] for r in planned["rows"] if r["class"].pk == class_id), None)
        if isinstance(target, int) and school_class.class_teacher_id:
            moved[target] = school_class.class_teacher_id
    before = dict(SchoolClass.objects.filter(pk__in=moved).values_list("pk", "class_teacher_id"))
    for target, teacher in moved.items():
        SchoolClass.objects.filter(pk=target).update(class_teacher_id=teacher)
    run_.options = {**run_.options, "class_teachers_before": {str(k): v for k, v in before.items()}}


def _tell_guardians(school, run_: PromotionRun, told) -> None:
    from apps.communication.services.outbox import tell_guardian

    # A class's name ("JHS 1A") comes from its level and section, not a column.
    names = {c.pk: c.name for c in SchoolClass.objects.select_related("level")}
    year = run_.to_year.short_name
    for student, outcome, from_class, to_class in told:
        try:
            if outcome == rules.PROMOTE:
                tell_guardian(
                    school,
                    student,
                    "student_promoted",
                    {
                        "class": names.get(from_class, ""),
                        "next_class": names.get(to_class, ""),
                        "year": year,
                    },
                    key=f"people.promoted:{run_.pk}:{student.pk}",
                    event=None,
                    email=False,
                )
            elif outcome == rules.GRADUATE:
                tell_guardian(
                    school,
                    student,
                    "student_graduated",
                    {"class": names.get(from_class, ""), "year": year},
                    key=f"people.graduated:{run_.pk}:{student.pk}",
                    event=None,
                    email=False,
                )
        except Exception:  # one guardian's message mustn't stop the rest
            logger.exception("Promotion message for student %s failed", student.pk)


def undo_problem(run_: PromotionRun) -> str | None:
    if run_.status != PromotionRun.Status.DONE:
        return "Only a finished promotion can be undone."
    from apps.attendance.models import Register
    from apps.exams.models import Score

    terms = run_.to_year.terms.all()
    if (
        Register.objects.filter(term__in=terms).exists()
        or Score.objects.filter(assessment__term__in=terms).exists()
    ):
        return (
            f"{run_.to_year.name} already has attendance or results, so the promotion "
            "can’t be undone. Move individual students instead."
        )
    return None


def undo(run_: PromotionRun, *, by=None, request=None) -> PromotionRun:
    problem = undo_problem(run_)
    if problem:
        raise Conflict(problem, code="cannot_undo")
    with atomic():
        entries = list(run_.entries.select_related("student"))
        Enrollment.objects.filter(
            pk__in=[e.enrollment_id for e in entries if e.enrollment_id]
        ).delete()
        for entry in entries:
            if entry.outcome in (rules.GRADUATE, rules.LEAVE):
                student = entry.student
                student.status = entry.previous_status or Student.Status.ACTIVE
                student.left_on = None
                student.leaving_reason = ""
                student.save(update_fields=["status", "left_on", "leaving_reason", "updated_at"])
                Enrollment.objects.filter(
                    student=student, year=run_.from_year, school_class_id=entry.from_class_id
                ).update(left_on=None)
        for class_id, teacher in (run_.options.get("class_teachers_before") or {}).items():
            SchoolClass.objects.filter(pk=int(class_id)).update(class_teacher_id=teacher)
        run_.status = PromotionRun.Status.UNDONE
        run_.undone_at = timezone.now()
        run_.save(update_fields=["status", "undone_at", "updated_at"])
        record_event(
            "people.promotion_undone",
            actor=by,
            target=run_,
            request=request,
            summary=f"{run_.from_year.name} → {run_.to_year.name}",
        )
    return run_


def marked_students(year: AcademicYear, *, q: str = ""):
    found = PromotionMark.objects.select_related("student").filter(year=year)
    if q:
        found = found.filter(
            Q(student__first_name__icontains=q) | Q(student__last_name__icontains=q)
        )
    return found
