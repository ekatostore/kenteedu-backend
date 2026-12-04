"""Parents & guardians (screen 05/06): one record per phone number, shared by siblings,
linked to students with a relationship, and invited to the parent portal by SMS."""

from django.db.models import Count, Q
from django.utils import timezone

from apps.access.models import Role, SchoolAccount
from apps.access.services import invitations, sessions
from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from ..models import Guardian, StudentGuardian

GUARDIAN_FIELDS = ("full_name", "phone", "email", "occupation", "address")


def find_or_create(values: dict, *, by=None) -> tuple[Guardian, bool]:
    """Siblings share guardians: the same phone number is the same guardian."""
    existing = Guardian.objects.filter(phone=values["phone"]).first()
    if existing is not None:
        for field in ("email", "occupation", "address"):
            if values.get(field) and not getattr(existing, field):
                setattr(existing, field, values[field])
        existing.save()
        return existing, False
    return Guardian.objects.create(**{f: values.get(f, "") for f in GUARDIAN_FIELDS}), True


def attach(student, link: dict, *, by=None, request=None) -> StudentGuardian:
    """link: {guardian (existing) | new: {...}, relationship, is_primary, can_pick_up,
    receives_invoices, invite_to_portal}."""
    guardian = link.get("guardian")
    if guardian is None:
        guardian, _ = find_or_create(link["new"], by=by)
    with atomic():
        if StudentGuardian.objects.filter(student=student, guardian=guardian).exists():
            raise Conflict(
                f"{guardian.full_name} is already linked to {student.short_name}.",
                code="already_linked",
            )
        first = not StudentGuardian.objects.filter(student=student).exists()
        is_primary = link.get("is_primary", first)
        if is_primary:
            StudentGuardian.objects.filter(student=student).update(is_primary=False)
        relation = StudentGuardian.objects.create(
            student=student,
            guardian=guardian,
            relationship=link.get("relationship") or "Guardian",
            is_primary=is_primary,
            can_pick_up=link.get("can_pick_up", True),
            receives_invoices=link.get("receives_invoices", True),
        )
        record_event(
            "people.guardian_linked",
            actor=by,
            target=student,
            summary=f"{guardian.full_name} ({relation.relationship}) → {student.short_name}",
            request=request,
        )
    if link.get("invite_to_portal"):
        invite(guardian, school=_school(request), by=by, request=request)
    return relation


def _school(request):
    school = getattr(getattr(request, "_request", request), "school", None)
    if school is None:
        raise ApiError("This only works on a school's address.", code="not_a_school")
    return school


def update_link(relation: StudentGuardian, data: dict, *, by=None, request=None):
    with atomic():
        if data.get("is_primary"):
            StudentGuardian.objects.filter(student=relation.student).exclude(pk=relation.pk).update(
                is_primary=False
            )
        for field in ("relationship", "is_primary", "can_pick_up", "receives_invoices"):
            if field in data:
                setattr(relation, field, data[field])
        relation.save()
    return relation


def unlink(relation: StudentGuardian, *, by=None, request=None) -> None:
    with atomic():
        student, guardian = relation.student, relation.guardian
        was_primary = relation.is_primary
        relation.delete()
        if was_primary:
            nxt = StudentGuardian.objects.filter(student=student).first()
            if nxt:
                StudentGuardian.objects.filter(pk=nxt.pk).update(is_primary=True)
        record_event(
            "people.guardian_unlinked",
            actor=by,
            target=student,
            summary=f"{guardian.full_name} from {student.short_name}",
            request=request,
        )


def update(guardian: Guardian, data: dict, *, by=None, request=None) -> Guardian:
    with atomic():
        phone = data.get("phone")
        if (
            phone
            and phone != guardian.phone
            and (Guardian.objects.filter(phone=phone).exclude(pk=guardian.pk).exists())
        ):
            raise Conflict(
                "Another guardian has that phone number.",
                code="phone_taken",
                extra={"phone": ["Another guardian has that number."]},
            )
        for field in GUARDIAN_FIELDS:
            if field in data:
                setattr(guardian, field, data[field])
        guardian.save()
        record_event(
            "people.guardian_updated",
            actor=by,
            target=guardian,
            summary=guardian.full_name,
            request=request,
        )
    return guardian


def invite(guardian: Guardian, *, school, by=None, request=None) -> SchoolAccount:
    """A parent-portal account, invited by SMS (and email if they have one)."""
    account = guardian.account
    if account is not None:
        if account.status == SchoolAccount.Status.SUSPENDED:
            # Back for a child who returned or a new sibling: portal access again.
            SchoolAccount.objects.filter(pk=account.pk).update(
                status=SchoolAccount.Status.ACTIVE
                if account.user.has_usable_password()
                else SchoolAccount.Status.INVITED,
                suspended_at=None,
                suspension_reason="",
            )
            account.refresh_from_db(fields=["status"])
        if account.status == SchoolAccount.Status.INVITED:
            invitations.resend(school, account, by=by, request=request)
        return account
    existing = SchoolAccount.objects.filter(user__phone=guardian.phone).first()
    if existing is not None:  # e.g. a teacher who is also a parent
        Guardian.objects.filter(pk=guardian.pk).update(account=existing)
        return existing
    role = Role.objects.get(key="parent")
    invitee = (
        invitations.Invitee(guardian.full_name, guardian.email, role, phone=guardian.phone)
        if guardian.email
        else invitations.Invitee(guardian.full_name, guardian.phone, role)
    )
    account = invitations.invite(
        school, invitee, by=by, send_email=True, send_sms=True, request=request
    )
    Guardian.objects.filter(pk=guardian.pk).update(account=account)
    guardian.account = account
    return account


def invite_many(guardians, *, school, by=None, request=None) -> dict:
    results = []
    for guardian in guardians:
        try:
            invite(guardian, school=school, by=by, request=request)
            results.append({"id": str(guardian.public_id), "ok": True})
        except ApiError as error:
            results.append({"id": str(guardian.public_id), "ok": False, "error": str(error.detail)})
    return {"results": results, "invited": sum(r["ok"] for r in results)}


def end_portal_access_for_leaver(student, *, by=None) -> None:
    """Guardians lose the portal when they have no other active child here."""
    from ..models import Student

    for link in student.guardian_links.select_related("guardian__account"):
        account = link.guardian.account
        if account is None or account.status == SchoolAccount.Status.SUSPENDED:
            continue
        others = StudentGuardian.objects.filter(
            guardian=link.guardian, student__status=Student.Status.ACTIVE
        ).exclude(student=student)
        if not others.exists():
            SchoolAccount.objects.filter(pk=account.pk).update(
                status=SchoolAccount.Status.SUSPENDED,
                suspended_at=timezone.now(),
                suspension_reason=f"{student.short_name} left the school"[:200],
            )
            invitations.revoke_all(account)
            sessions.end_all_sessions(account)
            record_event(
                "access.user_suspended",
                actor=by,
                target=account,
                summary=f"{account.user.full_name} · no children at the school",
            )


def with_counts(queryset):
    return queryset.select_related("account").annotate(children=Count("child_links", distinct=True))


def search(queryset, params):
    text = (params.get("q") or "").strip()
    if text:
        from apps.core.ghana import to_e164_ghana_phone

        phone = to_e164_ghana_phone(text)
        condition = Q(full_name__icontains=text) | Q(email__icontains=text)
        if phone:
            condition |= Q(phone=phone)
        condition |= Q(child_links__student__first_name__icontains=text) | Q(
            child_links__student__admission_number__iexact=text
        )
        queryset = queryset.filter(condition)
    portal = params.get("portal")
    if portal == "active":
        queryset = queryset.filter(account__status="active")
    elif portal == "invited":
        queryset = queryset.filter(account__status="invited")
    elif portal == "none":
        queryset = queryset.filter(Q(account__isnull=True) | Q(account__status="suspended"))
    return queryset.distinct().order_by("full_name")
