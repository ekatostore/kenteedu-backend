"""Teachers & staff (screens 05/04, 05/05, 05/10). Saving a staff member with a role sends
them an invitation (Phase 4), with any per-person permission tweaks."""

from django.utils import timezone

from apps.access import permissions as catalogue
from apps.access.models import SchoolAccount
from apps.access.services import invitations, sessions
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from ..models import Staff
from .numbers import next_staff_id

STAFF_FIELDS = (
    "title",
    "first_name",
    "last_name",
    "gender",
    "phone",
    "email",
    "date_of_birth",
    "ghana_card_number",
    "ssnit_number",
    "staff_type",
    "department",
    "position",
    "date_joined",
    "contract",
    "qualification",
)


def _tweaks(data: dict) -> tuple[dict, dict]:
    try:
        extra = catalogue.normalise(data.get("extra_permissions") or {})
        removed = {
            k: list(v)
            for k, v in (data.get("removed_permissions") or {}).items()
            if k in catalogue.BY_KEY
        }
    except catalogue.InvalidPermissions as error:
        raise ApiError(str(error), code="invalid_permissions") from error
    return extra, removed


def create(school, data: dict, *, by=None, request=None) -> Staff:
    role = data.get("role")
    with atomic():
        if data.get("email") and Staff.objects.filter(email__iexact=data["email"]).exists():
            raise Conflict(
                "Another staff member has that email.",
                code="email_taken",
                extra={"email": ["Another staff member has that email."]},
            )
        staff = Staff.objects.create(
            staff_id=(data.get("staff_id") or "").strip().upper() or next_staff_id(),
            **{f: data[f] for f in STAFF_FIELDS if f in data},
        )
        if role is not None:
            account = invitations.invite(
                school,
                invitations.Invitee(
                    staff.full_name,
                    staff.email or staff.phone,
                    role,
                    phone=staff.phone if staff.email else "",
                ),
                by=by,
                send_email=data.get("send_email", True),
                send_sms=data.get("send_sms", True),
                require_two_step=data.get("require_two_step", False),
                request=request,
            )
            account.extra_permissions, account.removed_permissions = _tweaks(data)
            account.save(update_fields=["extra_permissions", "removed_permissions", "updated_at"])
            staff.account = account
            staff.save(update_fields=["account", "updated_at"])
        _assign(staff, data)
        record_event(
            "people.staff_added",
            actor=by,
            target=staff,
            summary=f"{staff.full_name} · {staff.staff_id}"
            + (f" · {role.name}, invited" if role is not None else ""),
            request=request,
        )
    return staff


def _assign(staff: Staff, data: dict) -> None:
    """ "Class teacher of" and the teaching assignment (subject × classes)."""
    from apps.academics.models import ClassSubject, SchoolClass

    if "class_teacher_of" in data:
        if staff.account is None and data["class_teacher_of"]:
            raise ApiError(
                "Give this person a role first: class teachers sign in.", code="needs_account"
            )
        if staff.account is not None:
            SchoolClass.objects.filter(class_teacher=staff.account).update(class_teacher=None)
        for school_class in data["class_teacher_of"]:
            SchoolClass.objects.filter(pk=school_class.pk).update(class_teacher=staff.account)
    for item in data.get("teaching", []):
        for school_class in item["classes"]:
            ClassSubject.objects.update_or_create(
                school_class=school_class,
                subject=item["subject"],
                defaults={"teacher": staff, "periods_per_week": item["subject"].periods_per_week},
            )


def update(staff: Staff, data: dict, *, by=None, request=None) -> Staff:
    changed = []
    with atomic():
        for field in STAFF_FIELDS:
            if field in data and getattr(staff, field) != data[field]:
                setattr(staff, field, data[field])
                changed.append(field.replace("_", " "))
        staff.save()
        if staff.account is not None:
            account = staff.account
            if "first_name" in data or "last_name" in data:
                account.user.full_name = staff.full_name
                account.user.save(update_fields=["full_name"])
            if "extra_permissions" in data or "removed_permissions" in data:
                extra, removed = _tweaks(data)
                SchoolAccount.objects.filter(pk=account.pk).update(
                    extra_permissions=extra, removed_permissions=removed
                )
                # Permissions are read on every request, so they apply from the next page;
                # no need to sign the person out (G4).
                changed.append("permissions")
        _assign(staff, data)
        if changed:
            record_event(
                "people.staff_updated",
                actor=by,
                target=staff,
                summary="Changed " + ", ".join(changed)[:180],
                request=request,
            )
    return staff


def set_status(staff: Staff, status: str, *, by=None, request=None) -> Staff:
    """Active / On leave / Former staff. Former staff are signed out and suspended."""
    if status not in Staff.Status.values:
        raise ApiError("Unknown status.", code="invalid_status")
    with atomic():
        staff.status = status
        staff.left_on = timezone.localdate() if status == Staff.Status.FORMER else None
        staff.save()
        account = staff.account
        if account is not None:
            if status == Staff.Status.FORMER and account.status != "suspended":
                SchoolAccount.objects.filter(pk=account.pk).update(
                    status=SchoolAccount.Status.SUSPENDED,
                    suspended_at=timezone.now(),
                    suspension_reason="Left the school",
                )
                invitations.revoke_all(account)
                sessions.end_all_sessions(account)
            elif status != Staff.Status.FORMER and account.status == "suspended":
                SchoolAccount.objects.filter(pk=account.pk).update(
                    status=SchoolAccount.Status.ACTIVE
                    if account.user.has_usable_password()
                    else SchoolAccount.Status.INVITED,
                    suspended_at=None,
                    suspension_reason="",
                )
        record_event(
            "people.staff_status",
            actor=by,
            target=staff,
            summary=f"{staff.full_name}: {staff.get_status_display()}",
            request=request,
        )
    return staff


def search(params):
    from django.db.models import Q

    queryset = Staff.objects.select_related("department", "account__role", "account__user")
    tab = params.get("tab", "all")
    if tab == "teaching":
        queryset = queryset.filter(staff_type="teaching").exclude(status="former")
    elif tab == "non_teaching":
        queryset = queryset.filter(staff_type="non_teaching").exclude(status="former")
    elif tab == "invitations":
        queryset = queryset.filter(account__status="invited").exclude(status="former")
    elif tab == "former":
        queryset = queryset.filter(status="former")
    else:
        queryset = queryset.exclude(status="former")
    if params.get("department"):
        queryset = queryset.filter(department__public_id=params["department"])
    if params.get("role"):
        queryset = queryset.filter(account__role__key=params["role"])
    text = (params.get("q") or "").strip()
    if text:
        queryset = queryset.filter(
            Q(first_name__icontains=text)
            | Q(last_name__icontains=text)
            | Q(staff_id__iexact=text)
            | Q(email__icontains=text)
            | Q(position__icontains=text)
        )
    return queryset.order_by("last_name", "first_name")


def counts() -> dict:
    live = Staff.objects.exclude(status="former")
    return {
        "staff": live.count(),
        "teaching": live.filter(staff_type="teaching").count(),
        "non_teaching": live.filter(staff_type="non_teaching").count(),
        "invitations": live.filter(account__status="invited").count(),
        "former": Staff.objects.filter(status="former").count(),
    }
