"""School profile (wizard step 1, Settings → General), logo and modules.

The platform keeps its own copy of the name, type, contacts and modules (apps.tenancy.School):
it addresses emails, lists schools and decides which modules count. Changes here are written
to both, so they never drift apart.
"""

import hashlib

from django.db import transaction

from apps.audit.services import record_event
from apps.core.errors import ApiError
from apps.tenancy.context import atomic

from .. import logos
from .. import modules as catalogue
from ..models import SchoolLogo, SchoolProfile

# Settings fields the platform also keeps (profile field → tenancy.School field).
PLATFORM_COPY = {
    "name": "name",
    "school_type": "school_type",
    "region": "region",
    "city": "city",
    "email": "official_email",
    "phone": "phone",
}


def _platform_school(route):
    from apps.tenancy.models import School

    return School.objects.get(pk=route.pk)


def profile(route) -> SchoolProfile:
    found = SchoolProfile.objects.filter(pk=1).first()
    if found is None:  # schools set up before profiles existed
        school = _platform_school(route)
        found = SchoolProfile.objects.create(
            name=school.name,
            school_type=school.school_type,
            region=school.region,
            city=school.city,
            email=school.official_email,
            phone=school.phone,
            platform_school_id=school.public_id,
        )
    return found


def update(route, data: dict, *, by=None, request=None) -> SchoolProfile:
    record = profile(route)
    changed = []
    with atomic():
        for field, value in data.items():
            if getattr(record, field) != value:
                setattr(record, field, value)
                changed.append(field)
        if not changed:
            return record
        record.save()
        platform_changes = {
            PLATFORM_COPY[f]: getattr(record, f) for f in changed if f in PLATFORM_COPY
        }
        if platform_changes:
            school = _platform_school(route)
            for field, value in platform_changes.items():
                setattr(school, field, value)
            with transaction.atomic(using="default"):
                school.save()  # also refreshes the cached address lookup
        record_event(
            "school.profile_updated",
            actor=by,
            target=record,
            summary="Changed " + ", ".join(f.replace("_", " ") for f in changed)[:180],
            request=request,
        )
    return record


# --- logo -----------------------------------------------------------------------------------


def upload_logo(data: bytes, *, by=None, request=None) -> SchoolLogo:
    try:
        info = logos.inspect(data)
    except logos.LogoError as error:
        raise ApiError(str(error), code="invalid_logo", extra={"logo": [str(error)]}) from error
    with atomic():
        logo = SchoolLogo(
            content=data,
            content_type=info.content_type,
            width=info.width,
            height=info.height,
            sha256=hashlib.sha256(data).hexdigest(),
            uploaded_by=by,
        )
        logo.save()
        record_event("school.logo_uploaded", actor=by, summary=info.content_type, request=request)
    return logo


def current_logo() -> SchoolLogo | None:
    return SchoolLogo.objects.filter(pk=1).first()


def remove_logo(*, by=None, request=None) -> None:
    with atomic():
        SchoolLogo.objects.filter(pk=1).delete()
        record_event("school.logo_removed", actor=by, request=request)


# --- modules (wizard step 3, Settings → Modules) --------------------------------------------


def module_state(route) -> dict:
    from apps.access.models import Role

    enabled = set(_platform_school(route).allowed_modules or [])
    roles = {r.key: r.name for r in Role.objects.all()}
    return {
        "core": list(catalogue.CORE),
        "optional": [
            {
                "id": m.id,
                "label": m.label,
                "badge": m.badge,
                "description": m.description,
                "adds": m.adds,
                "roles": [roles[k] for k in m.roles if k in roles],
                "enabled": m.id in enabled,
            }
            for m in catalogue.OPTIONAL
        ],
        "enabled_count": len(enabled & catalogue.OPTIONAL_IDS),
        "optional_count": len(catalogue.OPTIONAL),
    }


def set_modules(route, ids, *, by=None, request=None) -> dict:
    try:
        wanted = catalogue.tidy(ids)
    except ValueError as error:
        raise ApiError(str(error), code="invalid_module") from error
    school = _platform_school(route)
    before = set(school.allowed_modules or [])
    if set(wanted) != before:
        school.allowed_modules = wanted
        with transaction.atomic(using="default"):
            school.save(update_fields=["allowed_modules", "updated_at"])  # clears the cache
        on = [catalogue.BY_ID[m].label for m in wanted if m not in before]
        off = [catalogue.BY_ID[m].label for m in before - set(wanted) if m in catalogue.BY_ID]
        record_event(
            "school.modules_changed",
            actor=by,
            summary="; ".join(
                part
                for part in (
                    f"On: {', '.join(on)}" if on else "",
                    f"Off: {', '.join(off)}" if off else "",
                )
                if part
            ),
            request=request,
        )
    return module_state(route)
