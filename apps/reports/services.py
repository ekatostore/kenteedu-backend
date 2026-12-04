"""Running reports for a person, and scheduled reports."""

import logging
from datetime import date

from django.utils import timezone

from apps.access import permissions as catalogue
from apps.audit.services import record_event
from apps.core.csvexport import csv_rows
from apps.core.errors import ApiError, NotFoundError

from .models import ScheduledReport
from .registry import REPORTS, SECTIONS, Context, Report, Table

logger = logging.getLogger(__name__)
MAX_RECIPIENTS = 10


def allowed(account, report: Report, enabled) -> bool:
    if not catalogue.module_enabled(report.module, enabled):
        return False
    if report.section == "finance" and account.role.data_scope != "all":
        return False  # school-wide money figures
    return "export" in account.permission_map().get(report.module, [])


def catalogue_for(account, enabled) -> list[dict]:
    sections = []
    for key, label in SECTIONS.items():
        items = [r for r in REPORTS.values() if r.section == key and allowed(account, r, enabled)]
        if items:
            module = catalogue.BY_KEY[items[0].module]
            sections.append(
                {
                    "key": key,
                    "label": label,
                    "module": module.optional,  # "fees" → the "Fees module" badge
                    "reports": [
                        {
                            "key": r.key,
                            "title": r.title,
                            "description": r.description,
                            "formats": list(r.formats),
                            "params": list(r.params),
                            "needs_class": r.needs_class,
                        }
                        for r in items
                    ],
                }
            )
    return sections


def get(key: str, account, enabled) -> Report:
    report = REPORTS.get(key)
    if report is None or not catalogue.module_enabled(report.module, enabled):
        raise NotFoundError("That report doesn’t exist.")
    if not allowed(account, report, enabled):
        raise ApiError(
            "Your role can’t download this report.", code="permission_denied", status=403
        )
    return report


def run(report: Report, account, term, params: dict, *, today: date | None = None):
    if report.needs_class and not params.get("class"):
        raise ApiError(
            "Choose a class for this report.", code="invalid", extra={"class": ["Choose a class."]}
        )
    fmt = params.get("format") or report.formats[0]
    if fmt not in report.formats:
        raise ApiError(f"This report comes as {', '.join(report.formats)}.", code="invalid")
    ctx = Context(
        account=account,
        term=term,
        params={**params, "format": fmt},
        today=today or timezone.localdate(),
    )
    return report.build(ctx), fmt


def as_csv(table: Table) -> str:
    return "".join(csv_rows(table.header, table.rows))


def audit(report: Report, account, term, *, request=None, scheduled: bool = False) -> None:
    record_event(
        "reports.downloaded" if not scheduled else "reports.emailed",
        actor=account.user,
        request=request,
        summary=f"{report.title} · {term.year.short_name} {term.name}",
    )


# --- schedules -----------------------------------------------------------------------------------


def _check(data: dict) -> None:
    if data.get("frequency") == "monthly" and not 1 <= data.get("day_of_month", 1) <= 28:
        raise ApiError(
            "Choose a day from 1 to 28.",
            code="invalid",
            extra={"day_of_month": ["Choose a day from 1 to 28."]},
        )
    if data.get("frequency") == "weekly" and not 0 <= data.get("weekday", 0) <= 6:
        raise ApiError("Choose a day of the week.", code="invalid")
    recipients = data.get("recipients")
    if recipients is not None and not 1 <= len(recipients) <= MAX_RECIPIENTS:
        raise ApiError(
            f"Send to between 1 and {MAX_RECIPIENTS} addresses.",
            code="invalid",
            extra={"recipients": ["Add at least one address."]},
        )


def save(
    data: dict, *, account, enabled, schedule: ScheduledReport | None = None, request=None
) -> ScheduledReport:
    get(data.get("report") or schedule.report, account, enabled)
    _check(data)
    schedule = schedule or ScheduledReport(owner=account)
    for field in ("report", "params", "frequency", "weekday", "day_of_month", "active"):
        if field in data:
            setattr(schedule, field, data[field])
    if "recipients" in data:
        schedule.recipients = sorted({e.strip().lower() for e in data["recipients"]})
    schedule.save()
    record_event(
        "reports.schedule_saved",
        actor=account.user,
        request=request,
        summary=f"{REPORTS[schedule.report].title} · {schedule.get_frequency_display()}"
        f" to {', '.join(schedule.recipients)}",
    )
    return schedule


def is_due(schedule: ScheduledReport, today: date) -> bool:
    if not schedule.active or schedule.last_sent_on == today:
        return False
    if schedule.frequency == ScheduledReport.Frequency.WEEKLY:
        return today.weekday() == schedule.weekday
    return today.day == schedule.day_of_month


def send(schedule: ScheduledReport, school, *, today: date | None = None) -> bool:
    """Build and email one scheduled report, as its owner (who must still be allowed)."""
    from apps.messaging.services import send_email
    from apps.timetable.services import term_for

    today = today or timezone.localdate()
    owner = schedule.owner
    report = REPORTS.get(schedule.report)
    try:
        if (
            report is None
            or owner.status != owner.Status.ACTIVE
            or not allowed(owner, report, school.enabled_modules)
        ):
            raise ApiError(
                "Whoever set this up can no longer see this report.", code="permission_denied"
            )
        term = term_for(today=today)
        params = {**schedule.params, "format": "csv"}
        if "csv" not in report.formats:
            raise ApiError("This report can’t be emailed as CSV.", code="invalid")
        table, _ = run(report, owner, term, params, today=today)
        content = as_csv(table).encode("utf-8")  # csv_rows already starts with the BOM
        send_email(
            to=list(schedule.recipients),
            template="scheduled_report",
            context={
                "school_name": school.name,
                "report_title": report.title,
                "term": f"{term.year.short_name} {term.name}",
                "date": today,
                "rows": len(table.rows),
                "frequency": schedule.get_frequency_display(),
            },
            purpose="scheduled_report",
            idempotency_key=f"{school.pk}:report:{schedule.pk}:{today.isoformat()}",
            attachments=[(f"{table.name}-{today.isoformat()}.csv", content, "text/csv")],
        )
        schedule.last_sent_on = today
        schedule.last_error = ""
        audit(report, owner, term, scheduled=True)
        sent = True
    except Exception as error:  # one schedule's problem mustn't stop the others
        logger.warning("Scheduled report %s not sent: %s", schedule.pk, error)
        schedule.last_error = str(error)[:300]
        sent = False
    schedule.save(update_fields=["last_sent_on", "last_error", "updated_at"])
    return sent


def send_due(school, *, today: date | None = None) -> int:
    today = today or timezone.localdate()
    return sum(
        send(s, school, today=today)
        for s in ScheduledReport.objects.select_related("owner__role", "owner__user").filter(
            active=True
        )
        if is_due(s, today)
    )
