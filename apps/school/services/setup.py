"""The setup wizard (screens 03–08): its progress, the team waiting to be invited, the
Review summary and Launch."""

from django.utils import timezone

from apps.audit.services import record_event
from apps.core.errors import ApiError
from apps.core.ghana import format_ghana_phone
from apps.core.identifiers import parse_identifier
from apps.tenancy.context import atomic

from .. import modules as catalogue
from ..models import SetupProgress
from . import profile as profile_service

STEP_LABELS = {
    "profile": ("School profile", "Name, contacts and logo"),
    "academic_year": ("Academic year", "Year, terms and grading"),
    "modules": ("Modules", "Choose what you need"),
    "classes": ("Classes", "Levels and sections"),
    "team": ("Team", "Invite staff and roles"),
    "review": ("Review", "Check and launch"),
}

# Roles the wizard can invite: staff only (parents and students come from their records).
NOT_IN_WIZARD = {"super_admin", "parent", "student"}


def state() -> dict:
    progress = SetupProgress.load()
    done = [s for s in SetupProgress.STEPS if s in progress.completed_steps]
    current = next((s for s in SetupProgress.STEPS if s not in done), "review")
    return {
        "launched": progress.launched,
        "launched_at": progress.launched_at,
        "current_step": current,
        "steps": [
            {
                "key": key,
                "number": number,
                "label": STEP_LABELS[key][0],
                "hint": STEP_LABELS[key][1],
                "done": key in done,
            }
            for number, key in enumerate(SetupProgress.STEPS, start=1)
        ],
    }


def mark_done(step: str) -> None:
    if step not in SetupProgress.STEPS:
        return
    progress = SetupProgress.load()
    if step not in progress.completed_steps:
        progress.completed_steps = [
            s for s in SetupProgress.STEPS if s in {*progress.completed_steps, step}
        ]
        progress.save(update_fields=["completed_steps", "updated_at"])


# --- step 5: the team ---------------------------------------------------------------------------


def team_roles(route) -> list:
    """Roles for the team step: staff roles whose module (if any) is on."""
    from apps.access.models import Role

    enabled = route.enabled_modules
    return [
        role
        for role in Role.objects.all()
        if role.key not in NOT_IN_WIZARD
        and role.kind == "staff"
        and (not role.module or role.module in enabled)
    ]


def save_team(route, rows: list[dict]) -> list[dict]:
    """Check and keep the rows (blank rows are dropped). Nobody is invited until launch."""
    roles = {role.key: role for role in team_roles(route)}
    clean, errors = [], {}
    seen = set()
    for index, row in enumerate(rows):
        name = " ".join((row.get("full_name") or "").split())
        contact = (row.get("identifier") or "").strip()
        role = (row.get("role") or "").strip()
        if not (name or contact or role):
            continue
        problems = {}
        if len(name) < 2:
            problems["full_name"] = ["Enter their full name."]
        parsed = parse_identifier(contact)
        if parsed is None:
            problems["identifier"] = ["Enter an email address or a Ghana phone number."]
        elif parsed.value in seen:
            problems["identifier"] = ["This person is listed twice."]
        if role not in roles:
            problems["role"] = ["Choose a role."]
        if problems:
            errors[str(index)] = problems
            continue
        seen.add(parsed.value)
        clean.append({"full_name": name, "identifier": parsed.value, "role": role})
    if errors:
        raise ApiError(
            "Check the highlighted rows.", code="validation_error", extra={"rows": errors}
        )
    progress = SetupProgress.load()
    progress.team = clean
    progress.save(update_fields=["team", "updated_at"])
    return clean


def team_rows() -> list[dict]:
    rows = SetupProgress.load().team or []
    return [
        {
            **row,
            "display": format_ghana_phone(row["identifier"])
            if row["identifier"].startswith("+")
            else row["identifier"],
        }
        for row in rows
    ]


# --- step 6: review & launch -----------------------------------------------------------------


def problems(route) -> list[dict]:
    """What still stops the school from launching, with the step to fix it."""
    from apps.academics.models import GradingScale, SchoolClass
    from apps.academics.services.years import current_year

    found = []
    record = profile_service.profile(route)
    if not (record.name and record.email and record.phone):
        found.append(
            {"step": "profile", "detail": "Add the school’s name, official email and phone number."}
        )
    year = current_year()
    if year is None or not year.terms.exists():
        found.append({"step": "academic_year", "detail": "Set the academic year and its terms."})
    if not GradingScale.objects.exists():
        found.append({"step": "academic_year", "detail": "Choose a grading scale."})
    if not SchoolClass.objects.filter(level__deleted_at__isnull=True).exists():
        found.append({"step": "classes", "detail": "Add at least one class."})
    return found


def review(route) -> dict:
    """The six cards on screen 08."""
    from apps.academics.models import GradingScale
    from apps.academics.services import structure
    from apps.academics.services.years import current_year
    from apps.tenancy.models import Subscription

    record = profile_service.profile(route)
    year = current_year()
    terms = list(year.terms.all()) if year else []
    scale = GradingScale.objects.filter(is_default=True).first()
    modules = profile_service.module_state(route)
    on = [m["label"] for m in modules["optional"] if m["enabled"]]
    off = [m["label"] for m in modules["optional"] if not m["enabled"]]
    team = team_rows()
    from apps.access.models import Role

    role_names = {r.key: r.name for r in Role.objects.all()}
    subscription = Subscription.objects.select_related("plan").filter(school_id=route.pk).first()
    type_label = _school_type_label(record.school_type)
    return {
        "profile": {
            "name": record.name,
            "short_name": record.short_name,
            "type": type_label,
            "ownership": record.get_ownership_display() if record.ownership else "",
            "place": ", ".join(p for p in (record.city, record.region) if p),
            "logo": profile_service.current_logo() is not None,
        },
        "academic_year": {
            "name": year.name if year else None,
            "terms": len(terms),
            "first_term": {
                "name": terms[0].name,
                "starts_on": terms[0].starts_on,
                "ends_on": terms[0].ends_on,
            }
            if terms
            else None,
            "grading": {
                "name": scale.name,
                "class_score_weight": scale.class_score_weight,
                "exam_weight": scale.exam_weight,
            }
            if scale
            else None,
        },
        "modules": {"core": len(catalogue.CORE), "on": on, "off": off},
        "classes": structure.summary(),
        "team": {
            "invitations": len(team),
            "roles": sorted({role_names.get(r["role"], r["role"]) for r in team}),
        },
        "subscription": {
            "plan": subscription.plan.label,
            "price_per_student": subscription.plan.price_per_student,
            "per": subscription.plan.per,
            "status": subscription.status,
            "trial_ends_on": subscription.trial_ends_on,
            "renews_on": subscription.renews_on,
        }
        if subscription
        else None,
        "problems": problems(route),
    }


def _school_type_label(value: str) -> str:
    from apps.onboarding.options import SCHOOL_TYPES

    return dict(SCHOOL_TYPES).get(value, value)


def launch(route, *, by, confirm: bool, request=None) -> dict:
    from apps.access.models import Role
    from apps.access.services import invitations

    if not confirm:
        raise ApiError(
            "Confirm the details and agree to the terms of service.",
            code="confirmation_required",
            extra={"confirm": ["Tick the box to confirm."]},
        )
    progress = SetupProgress.load()
    if progress.launched:
        raise ApiError("This school is already launched.", code="already_launched")
    missing = problems(route)
    if missing:
        raise ApiError(missing[0]["detail"], code="setup_incomplete", extra={"problems": missing})

    results = []
    roles = {role.key: role for role in Role.objects.all()}
    for row in progress.team or []:
        try:
            account = invitations.invite(
                route,
                invitations.Invitee(row["full_name"], row["identifier"], roles[row["role"]]),
                by=by,
                request=request,
            )
            results.append(
                {"full_name": row["full_name"], "ok": True, "id": str(account.public_id)}
            )
        except (ApiError, KeyError) as error:
            detail = str(getattr(error, "detail", "That role no longer exists."))
            results.append({"full_name": row["full_name"], "ok": False, "error": detail})
    with atomic():
        progress.launched_at = timezone.now()
        progress.launched_by = by
        progress.team = []
        progress.completed_steps = list(SetupProgress.STEPS)
        progress.save()
        record_event(
            "school.launched",
            actor=by,
            summary=f"{sum(r['ok'] for r in results)} invitation(s) sent",
            request=request,
        )
    return {
        "launched_at": progress.launched_at,
        "invitations": results,
        "redirect_to": "/dashboard",
    }
