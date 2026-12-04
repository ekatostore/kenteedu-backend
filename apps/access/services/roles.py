"""Settings → Roles & permissions (screen 04)."""

from django.db.models import Count, Q
from django.utils.text import slugify

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .. import permissions as catalogue
from ..models import Role, SchoolAccount


class RoleLocked(ApiError):
    status_code = 403
    default_code = "role_locked"
    default_detail = "This is a system role. It can’t be changed."


def with_counts():
    return Role.objects.annotate(
        users=Count(
            "accounts",
            filter=Q(accounts__deleted_at__isnull=True)
            & ~Q(accounts__status=SchoolAccount.Status.SUSPENDED),
        )
    )


def _clean_permissions(raw) -> dict:
    try:
        return catalogue.normalise(raw)
    except catalogue.InvalidPermissions as error:
        raise ApiError(
            str(error), code="invalid_permissions", extra={"permissions": [str(error)]}
        ) from error


def _unique_key(name: str) -> str:
    base = slugify(name).replace("-", "_")[:34] or "role"
    key, n = base, 2
    while Role.all_objects.filter(key=key).exists():
        key, n = f"{base}_{n}", n + 1
    return key


def _check_name(name: str, *, exclude: int | None = None) -> str:
    name = name.strip()
    taken = Role.objects.filter(name__iexact=name)
    if exclude:
        taken = taken.exclude(pk=exclude)
    if taken.exists():
        raise Conflict(
            "There’s already a role with that name.",
            code="role_name_taken",
            extra={"name": ["There’s already a role with that name."]},
        )
    return name


def create(data: dict, *, by, request=None) -> Role:
    source = None
    if data.get("copy_from"):
        source = Role.objects.filter(key=data["copy_from"]).first()
        if source is None:
            raise ApiError("That role doesn’t exist.", code="invalid_role")
    with atomic():
        role = Role.objects.create(
            key=_unique_key(data["name"]),
            name=_check_name(data["name"]),
            description=data.get("description", ""),
            data_scope=data.get("data_scope") or (source.data_scope if source else "all"),
            kind=data.get("kind") or (source.kind if source else "staff"),
            module=data.get("module", "") or (source.module if source else ""),
            requires_two_step=data.get(
                "requires_two_step", source.requires_two_step if source else False
            ),
            permissions=_clean_permissions(
                data.get("permissions", source.permissions if source else {})
            ),
        )
        record_event(
            "access.role_created",
            actor=by,
            target=role,
            summary=role.name + (f" · copied from {source.name}" if source else ""),
            request=request,
        )
    return role


def update(role: Role, data: dict, *, by, request=None) -> Role:
    if role.is_system:
        raise RoleLocked()
    changes = []
    with atomic():
        locked = Role.objects.select_for_update().get(pk=role.pk)
        if "name" in data and data["name"].strip() != locked.name:
            locked.name = _check_name(data["name"], exclude=locked.pk)
            changes.append("name")
        for field in ("description", "data_scope", "kind", "module"):
            if field in data and data[field] != getattr(locked, field):
                setattr(locked, field, data[field])
                changes.append(field.replace("_", " "))
        wanted = data.get("requires_two_step")
        if wanted is False:
            from ..platform_rules import two_step_forced

            # Refused even if the role's own box is already off: KenteEdu's rule decides.
            if two_step_forced(locked):
                raise ApiError(
                    f"KenteEdu requires two-step verification for {locked.name}s at every school.",
                    code="two_step_forced",
                    status=409,
                )
        if wanted is not None and wanted != locked.requires_two_step:
            locked.requires_two_step = wanted
            changes.append("two-step " + ("required" if wanted else "optional"))
        if "permissions" in data:
            permissions = _clean_permissions(data["permissions"])
            if locked.is_protected:
                # School Admins always keep Users, Roles, Settings and the Audit log, so
                # nobody can lock the school out of its own settings.
                full = catalogue.full()
                permissions.update({key: full[key] for key in catalogue.ADMIN_MODULES})
            if permissions != locked.permissions:
                locked.permissions = permissions
                changes.append("permissions")
        if changes:
            locked.save()
            record_event(
                "access.role_updated",
                actor=by,
                target=locked,
                summary=f"{locked.name}: changed " + ", ".join(changes),
                request=request,
            )
    return locked


def delete(role: Role, *, by, request=None) -> None:
    if role.is_system or role.is_protected:
        raise RoleLocked("This role can’t be deleted.")
    if SchoolAccount.all_objects.filter(role=role).exists():
        raise Conflict(
            "People still have this role. Give them another role first.", code="role_in_use"
        )
    with atomic():
        role.delete(by=by)
        record_event(
            "access.role_deleted", actor=by, target=role, summary=role.name, request=request
        )
