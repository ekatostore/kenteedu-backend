"""Announcements (screens 07/01, 07/02): who an audience reaches, sending by app, SMS and
email (now or scheduled), the feed, read receipts and the Reach panel.

Sending happens in a background job (send_announcement): it can take a while for the whole
school, and it's safe to run twice (recipients are kept, SMS and email chunks are logged
with keys, so nothing goes out twice)."""

from dataclasses import dataclass
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Count, Q
from django.utils import timezone

from apps.academics.models import SchoolClass
from apps.access.models import SchoolAccount
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.people.models import Enrollment, Guardian, Staff, Student
from apps.tenancy.context import atomic, on_commit

from .. import rules
from ..models import Announcement, AnnouncementRecipient
from . import common

MAX_SCHEDULE_DAYS = 90


@dataclass
class Person:
    account: SchoolAccount | None
    kind: str
    name: str
    phone: str = ""
    email: str = ""


# --- who an audience reaches --------------------------------------------------------------------


def _staff(people: dict, campus=None) -> None:
    accounts = SchoolAccount.objects.select_related("user").filter(
        status=SchoolAccount.Status.ACTIVE, role__kind="staff"
    )
    if campus is not None:  # that campus's staff, and staff who work school-wide
        accounts = accounts.filter(Q(campuses__isnull=True) | Q(campuses=campus)).distinct()
    for account in accounts:
        people.setdefault(
            f"a{account.pk}",
            Person(
                account,
                "staff",
                account.user.full_name,
                account.user.phone or "",
                account.user.email or "",
            ),
        )
    if campus is not None:
        return  # staff without a sign-in have no campus: a campus message isn't for them
    for staff in Staff.objects.filter(account__isnull=True).exclude(status="former"):
        people.setdefault(
            f"s{staff.pk}", Person(None, "staff", staff.full_name, staff.phone, staff.email)
        )


def _guardians(people: dict, students) -> None:
    for guardian in (
        Guardian.objects.select_related("account__user")
        .filter(child_links__student__in=students)
        .distinct()
    ):
        account = (
            guardian.account if guardian.account and guardian.account.status == "active" else None
        )
        key = f"a{account.pk}" if account else f"g{guardian.pk}"
        people.setdefault(
            key, Person(account, "parent", guardian.full_name, guardian.phone, guardian.email)
        )


def _students(people: dict, students) -> None:
    for student in students.filter(account__status="active").select_related("account__user"):
        user = student.account.user
        people.setdefault(
            f"a{student.account_id}",
            Person(
                student.account, "student", student.short_name, user.phone or "", user.email or ""
            ),
        )


def _active_students(classes=None, campus=None):
    from apps.academics.services.years import current_year

    queryset = Student.objects.filter(status=Student.Status.ACTIVE)
    if campus is not None:
        from apps.campuses.services import students_in

        queryset = queryset.filter(pk__in=students_in([campus.pk]).values("pk"))
    if classes is not None:
        year = current_year()
        queryset = queryset.filter(
            pk__in=Enrollment.objects.filter(
                year=year, school_class__in=classes, left_on__isnull=True
            ).values("student")
        )
    return queryset


def audience(
    kind: str,
    *,
    classes=(),
    include_parents=True,
    include_class_teachers=True,
    campus=None,
    students=(),
) -> list[Person]:
    """`campus` (Multi-Campus): only that campus's staff, students and families.
    `students` (audience "guardians", G4): their guardians, once each."""
    people: dict[str, Person] = {}
    if kind == "guardians":
        chosen = Student.objects.filter(
            pk__in=[s.pk for s in students], status=Student.Status.ACTIVE
        )
        _guardians(people, chosen)
    if kind in ("everyone", "staff"):
        _staff(people, campus)
    if kind in ("everyone", "parents"):
        _guardians(people, _active_students(campus=campus))
    if kind in ("everyone", "students"):
        _students(people, _active_students(campus=campus))
    if kind == "classes":
        students = _active_students(list(classes))
        _students(people, students)
        if include_parents:
            _guardians(people, students)
        if include_class_teachers:
            for school_class in classes:
                account = school_class.class_teacher
                if account is not None and account.status == "active":
                    people.setdefault(
                        f"a{account.pk}",
                        Person(
                            account,
                            "staff",
                            account.user.full_name,
                            account.user.phone or "",
                            account.user.email or "",
                        ),
                    )
    return list(people.values())


def sms_text(title: str, body: str, school_name: str) -> str:
    from apps.messaging.gsm import to_gsm

    return to_gsm(f"{school_name}: {title}\n{body}".strip())


def estimate(
    kind: str,
    classes,
    include_parents: bool,
    include_class_teachers: bool,
    *,
    title: str,
    body: str,
    school_name: str,
    campus=None,
    students=(),
) -> dict:
    """The numbers under each channel on the form."""
    people = audience(
        kind,
        classes=classes,
        include_parents=include_parents,
        include_class_teachers=include_class_teachers,
        campus=campus,
        students=students,
    )
    parts = rules.sms_info(sms_text(title, body, school_name))["parts"]
    phones = sum(1 for p in people if p.phone)
    return {
        "people": len(people),
        "app": sum(1 for p in people if p.account),
        "sms": phones,
        "sms_parts": parts,
        "credits": rules.credits(phones, parts),
        "email": sum(1 for p in people if p.email),
        "sms_info": rules.sms_info(body),
    }


# --- writing, scheduling, sending ----------------------------------------------------------------


def _check(data: dict, account, *, sending: bool) -> None:
    whole_school = common.whole_school(account)
    channels = data.get("channels", [])
    problems = rules.channel_problems(channels, whole_school=whole_school) if sending else []
    if problems:
        raise ApiError(problems[0], code="invalid_channels", extra={"channels": problems})
    if not whole_school:
        if data.get("audience") != "classes":
            raise ApiError(
                "Teachers send announcements to their own classes.",
                code="permission_denied",
                status=403,
            )
        allowed = set(common.own_classes(account).values_list("pk", flat=True))
        if not {c.pk for c in data.get("classes", [])} <= allowed:
            raise ApiError(
                "You can only send announcements to the classes you teach.",
                code="permission_denied",
                status=403,
            )
        if data.get("pinned"):
            raise ApiError(
                "Only the office can pin announcements.", code="permission_denied", status=403
            )
    if data.get("audience") == "guardians":
        if not whole_school:
            raise ApiError(
                "Only the office can message chosen students’ guardians.",
                code="permission_denied",
                status=403,
            )
        if sending and not data.get("students"):
            raise ApiError(
                "Choose at least one student.",
                code="invalid",
                extra={"students": ["Choose at least one student."]},
            )
        from apps.people.services.scope import students_for

        seen = set(
            students_for(account)
            .filter(pk__in=[s.pk for s in data.get("students", [])])
            .values_list("pk", flat=True)
        )
        if any(s.pk not in seen for s in data.get("students", [])):
            raise ApiError(
                "You can only message the guardians of students you can see.",
                code="permission_denied",
                status=403,
            )
    if data.get("audience") == "classes" and not data.get("classes") and sending:
        raise ApiError(
            "Choose at least one class.",
            code="invalid",
            extra={"classes": ["Choose at least one class."]},
        )


def save(
    data: dict, *, account, announcement: Announcement | None = None, request=None, school=None
) -> Announcement:
    """Save draft / Schedule / Send now. data["delivery"]: "draft", "now" or "schedule"."""
    delivery = data.get("delivery", "draft")
    merged = {
        "audience": data.get("audience", announcement.audience if announcement else "everyone"),
        "classes": data.get("classes", list(announcement.classes.all()) if announcement else []),
        "students": data.get("students", list(announcement.students.all()) if announcement else []),
        "channels": data.get("channels", announcement.channels if announcement else []),
        "pinned": data.get("pinned", announcement.pinned if announcement else False),
    }
    _check(merged, account, sending=delivery != "draft")
    new_file = data.get("attachment")
    if new_file is not None and (announcement is None or announcement.attachment_id != new_file.pk):
        common.own_attachment(new_file, account)
    if announcement is not None and announcement.status not in (
        Announcement.Status.DRAFT,
        Announcement.Status.SCHEDULED,
    ):
        raise Conflict("This announcement has been sent.", code="already_sent")
    when = data.get("scheduled_for")
    if delivery == "schedule":
        now = timezone.now()
        if when is None or when <= now:
            raise ApiError(
                "Choose a time in the future.",
                code="invalid",
                extra={"scheduled_for": ["Choose a time in the future."]},
            )
        if when > now + timedelta(days=MAX_SCHEDULE_DAYS):
            raise ApiError(f"Schedule up to {MAX_SCHEDULE_DAYS} days ahead.", code="invalid")
    with atomic():
        if announcement is None:
            announcement = Announcement(
                author=account.user, author_label=account.display_title or account.role.name
            )
        for field in (
            "title",
            "body",
            "audience",
            "include_parents",
            "include_class_teachers",
            "channels",
            "pinned",
            "attachment",
        ):
            if field in data:
                setattr(announcement, field, data[field])
        if "campus" in data or announcement.pk is None:
            announcement.campus = campus_for(
                account, data.get("campus", announcement.campus if announcement.pk else None)
            )
        announcement.status = {
            "draft": Announcement.Status.DRAFT,
            "schedule": Announcement.Status.SCHEDULED,
            "now": Announcement.Status.SENDING,
        }[delivery]
        announcement.scheduled_for = when if delivery == "schedule" else None
        announcement.save()
        if "classes" in data:
            announcement.classes.set(data["classes"])
        if "students" in data:
            announcement.students.set(data["students"])
        if delivery == "now":
            _queue(school, announcement)
        action = {"draft": "drafted", "schedule": "scheduled", "now": "sent"}[delivery]
        record_event(
            f"communication.announcement_{action}",
            actor=account.user,
            target=announcement,
            summary=announcement.title,
            request=request,
        )
    return announcement


def _queue(school, announcement: Announcement) -> None:
    from ..tasks import send_announcement

    on_commit(lambda: send_announcement.delay(school.pk, announcement.pk))


def send_due(school, *, now=None) -> int:
    """Scheduled announcements whose time has come (run every minute by Celery beat)."""
    now = now or timezone.now()
    due = list(
        Announcement.objects.filter(
            status=Announcement.Status.SCHEDULED, scheduled_for__lte=now
        ).values_list("pk", flat=True)
    )
    for pk in due:
        updated = Announcement.objects.filter(pk=pk, status=Announcement.Status.SCHEDULED).update(
            status=Announcement.Status.SENDING
        )
        if updated:
            from ..tasks import send_announcement

            send_announcement.delay(school.pk, pk)
    return len(due)


def deliver(school, announcement: Announcement) -> dict:
    """The job: record who it reaches, then in-app, SMS (Arkesel, 100 numbers a call) and
    email (Resend batches). Safe to repeat."""
    from apps.messaging.services import send_bulk_email, send_sms
    from apps.notifications.events import NEW_ANNOUNCEMENT
    from apps.notifications.models import Notification, NotificationPreference

    from . import notify
    from .templates import school_values

    values = school_values(school)
    with atomic():
        if not announcement.recipients.exists():
            people = audience(
                announcement.audience,
                classes=list(announcement.classes.all()),
                include_parents=announcement.include_parents,
                include_class_teachers=announcement.include_class_teachers,
                campus=announcement.campus,
                students=list(announcement.students.all()),
            )
            AnnouncementRecipient.objects.bulk_create(
                [
                    AnnouncementRecipient(
                        announcement=announcement,
                        account=p.account,
                        kind=p.kind,
                        name=p.name[:150],
                        phone=p.phone or "",
                        email=p.email or "",
                    )
                    for p in people
                ]
            )
        recipients = list(announcement.recipients.select_related("account__user"))
        if "app" in announcement.channels:
            users = [r.account.user for r in recipients if r.account_id]
            muted = set(
                NotificationPreference.objects.filter(
                    user__in=users, event=NEW_ANNOUNCEMENT, in_app=False
                ).values_list("user_id", flat=True)
            )
            dedupe = f"{NEW_ANNOUNCEMENT}:announcement:{announcement.public_id}"
            have = set(
                Notification.objects.filter(dedupe_key=dedupe).values_list(
                    "recipient_id", flat=True
                )
            )
            Notification.objects.bulk_create(
                [
                    Notification(
                        recipient=user,
                        event=NEW_ANNOUNCEMENT,
                        category="communication",
                        title=announcement.title[:200],
                        body=rules.snippet(announcement.body, 300),
                        link=f"/announcements/{announcement.public_id}",
                        dedupe_key=dedupe,
                    )
                    for user in users
                    if user.pk not in muted and user.pk not in have
                ]
            )
            # Phone notifications for the people told just now (a repeat run tells nobody twice).
            told = {u.pk for u in users if u.pk not in muted and u.pk not in have}
            notify.push_to(
                school,
                NEW_ANNOUNCEMENT,
                notify.wants_push(
                    [
                        r.account
                        for r in recipients
                        if r.account_id
                        and r.account.user_id in told
                        and r.account.status == SchoolAccount.Status.ACTIVE
                    ],
                    NEW_ANNOUNCEMENT,
                ),
                title=announcement.title,
                body=rules.snippet(announcement.body, 160),
                link=f"/announcements/{announcement.public_id}",
                key=dedupe,
            )
    phones = sorted({r.phone for r in recipients if r.phone})
    emails = sorted({r.email.lower() for r in recipients if r.email})
    sms_sent = email_sent = 0
    if "sms" in announcement.channels and phones:
        text = sms_text(announcement.title, announcement.body, values["school_name"])
        for index in range(0, len(phones), 100):
            send_sms(
                to=phones[index : index + 100],
                message=text,
                purpose="communication.announcement",
                idempotency_key=f"announcement:{announcement.public_id}:sms:{index // 100}",
            )
        sms_sent = len(phones)
    if "email" in announcement.channels and emails:
        context = {
            "subject": announcement.title,
            "text": announcement.body
            + (
                "\n\n(There's an attachment: open the announcement in the portal to see it.)"
                if announcement.attachment_id
                else ""
            ),
            "school_name": values["school_name"],
            "link": values["portal_link"],
            "link_label": "Open the portal",
        }
        email_sent = send_bulk_email(
            to=emails,
            template="school_message",
            context=context,
            purpose="communication.announcement",
            idempotency_key=f"announcement:{announcement.public_id}:email",
        )
    parts = rules.sms_info(sms_text(announcement.title, announcement.body, values["school_name"]))[
        "parts"
    ]
    with atomic():
        announcement.status = Announcement.Status.SENT
        announcement.sent_at = announcement.sent_at or timezone.now()
        announcement.sms_parts = parts if sms_sent else 0
        announcement.totals = {
            "people": len(recipients),
            "app": sum(1 for r in recipients if r.account_id),
            "sms": sms_sent,
            "email": email_sent,
            "credits": rules.credits(sms_sent, parts),
        }
        announcement.save()
    return announcement.totals


# --- reading ------------------------------------------------------------------------------------


def can_manage(account) -> bool:
    return common.whole_school(account)


def campus_for(account, campus):
    """Multi-Campus: who an announcement is for. Staff limited to campuses post to one of
    theirs; others choose a campus or the whole school (None)."""
    from apps.campuses import services as campuses

    if not campuses.on():
        return None
    if campuses.allowed(account) is None:
        return campus
    return campuses.check_campus(account, campus)


def feed(account, *, audience_filter: str = "", q: str = ""):
    queryset = (
        Announcement.objects.filter(status=Announcement.Status.SENT)
        .select_related("author")
        .prefetch_related("classes__level")
        .annotate(
            reached=Count("recipients", filter=Q(recipients__account__isnull=False)),
            read=Count("recipients", filter=Q(recipients__read_at__isnull=False)),
        )
    )
    if not can_manage(account):
        queryset = queryset.filter(
            Q(recipients__account=account) | Q(author=account.user)
        ).distinct()
    else:
        from apps.campuses.services import limit_by_campus_field

        queryset = limit_by_campus_field(account, queryset)
    if audience_filter in rules.AUDIENCES:
        queryset = queryset.filter(audience=audience_filter)
    if q.strip():
        queryset = queryset.filter(Q(title__icontains=q.strip()) | Q(body__icontains=q.strip()))
    return queryset.order_by("-pinned", "-sent_at")


def pending(account):
    """Scheduled & drafts: everyone's for the office, your own otherwise."""
    queryset = Announcement.objects.filter(
        status__in=(
            Announcement.Status.DRAFT,
            Announcement.Status.SCHEDULED,
            Announcement.Status.SENDING,
        )
    )
    if not can_manage(account):
        queryset = queryset.filter(author=account.user)
    return queryset.order_by("status", "scheduled_for", "-updated_at")


def visible(account, announcement: Announcement) -> bool:
    if can_manage(account) or announcement.author_id == account.user.pk:
        return True
    return (
        announcement.status == Announcement.Status.SENT
        and announcement.recipients.filter(account=account).exists()
    )


def read_ids(account, announcements) -> set[int]:
    return set(
        AnnouncementRecipient.objects.filter(
            account=account, announcement__in=announcements, read_at__isnull=False
        ).values_list("announcement_id", flat=True)
    )


def mark_read(account, announcement: Announcement) -> None:
    from apps.notifications.events import NEW_ANNOUNCEMENT
    from apps.notifications.models import Notification

    now = timezone.now()
    AnnouncementRecipient.objects.filter(
        announcement=announcement, account=account, read_at__isnull=True
    ).update(read_at=now)
    Notification.objects.filter(
        recipient=account.user,
        read_at__isnull=True,
        dedupe_key=f"{NEW_ANNOUNCEMENT}:announcement:{announcement.public_id}",
    ).update(read_at=now, updated_at=now)


def reach() -> dict:
    """The Reach panel: sent this month, average read rate, SMS credits left."""
    start = timezone.localdate().replace(day=1)
    month = Announcement.objects.filter(
        status=Announcement.Status.SENT, sent_at__date__gte=start
    ).annotate(
        reached=Count("recipients", filter=Q(recipients__account__isnull=False)),
        read=Count("recipients", filter=Q(recipients__read_at__isnull=False)),
    )
    rates = [a.read / a.reached for a in month if a.reached]
    return {
        "sent_this_month": len(month),
        "average_read_rate": round(100 * sum(rates) / len(rates)) if rates else None,
        "sms_credits": sms_credits(),
    }


def sms_credits() -> int | None:
    """Arkesel's balance, checked at most every 10 minutes."""
    from apps.messaging.services import get_sms_backend

    cached = cache.get("communication:sms-credits")
    if cached is not None:
        return None if cached == -1 else cached
    try:
        value = get_sms_backend().balance()
    except Exception:  # never let the balance check break the page
        value = None
    cache.set("communication:sms-credits", -1 if value is None else value, 600)
    return value


def audience_tags(announcement: Announcement) -> list[str]:
    where = [announcement.campus.name] if announcement.campus_id else []
    if announcement.audience == "guardians":
        count = announcement.students.count()
        return [*where, f"Guardians of {count} {'student' if count == 1 else 'students'}"]
    if announcement.audience != "classes":
        return [*where, rules.AUDIENCES[announcement.audience].replace("All ", "").capitalize()]
    names = sorted(c.name for c in announcement.classes.all())
    tags = [", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")]
    if announcement.include_parents:
        tags.append("Parents")
    return tags


def classes_for_form(account):
    return (
        SchoolClass.objects.select_related("level").filter(
            pk__in=common.own_classes(account).values("pk")
        )
        if not common.whole_school(account)
        else _campus_classes(account, SchoolClass.objects.select_related("level"))
    )


def _campus_classes(account, queryset):
    from apps.campuses.services import limit_classes

    return limit_classes(account, queryset)
