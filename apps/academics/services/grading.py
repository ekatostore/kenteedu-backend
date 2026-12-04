"""Grading scales (wizard step 2 and Academic setup → Grading scales, screen 15)."""

from apps.audit.services import record_event
from apps.core.errors import ApiError, Conflict
from apps.tenancy.context import atomic

from .. import rules, templates
from ..models import GradeBand, GradeLevel, GradingScale


class InvalidScale(ApiError):
    status_code = 400
    default_code = "invalid_scale"


def preset(key: str) -> dict:
    found = templates.GRADING_TEMPLATES.get(key)
    if found is None:
        raise ApiError("That grading preset doesn’t exist.", code="invalid_template")
    return {
        "template": key,
        "name": found["name"],
        "class_score_weight": 30,
        "exam_weight": 70,
        "rounding": "nearest",
        "bands": [
            {
                "grade": b.grade,
                "low": b.low,
                "high": b.high,
                "interpretation": b.interpretation,
                "remark": b.remark,
            }
            for b in found["bands"]
        ],
        "groups": list(found["groups"]),
    }


def _check(data: dict) -> None:
    problems = rules.band_problems(
        [rules.BandInput(str(b["grade"]), int(b["low"]), int(b["high"])) for b in data["bands"]]
    ) + rules.weight_problems(data["class_score_weight"], data["exam_weight"])
    if problems:
        raise InvalidScale(problems[0], extra={"problems": problems})


def save_scale(data: dict, *, scale: GradingScale | None = None, by=None, request=None):
    """Create or replace a scale, its bands and which grade levels use it."""
    _check(data)
    with atomic():
        clash = GradingScale.objects.filter(name__iexact=data["name"].strip())
        if scale is not None:
            clash = clash.exclude(pk=scale.pk)
        if clash.exists():
            raise Conflict(
                "There’s already a scale with that name.",
                code="scale_exists",
                extra={"name": ["There’s already a scale with that name."]},
            )
        creating = scale is None
        scale = scale or GradingScale(template=data.get("template", ""))
        scale.name = data["name"].strip()
        scale.class_score_weight = data["class_score_weight"]
        scale.exam_weight = data["exam_weight"]
        scale.rounding = data.get("rounding", "nearest")
        if data.get("is_default") or not GradingScale.objects.exclude(pk=scale.pk).exists():
            GradingScale.objects.exclude(pk=scale.pk).update(is_default=False)
            scale.is_default = True
        scale.save()
        scale.bands.all().delete()
        GradeBand.objects.bulk_create(
            [
                GradeBand(
                    scale=scale,
                    grade=str(b["grade"]).strip(),
                    low=b["low"],
                    high=b["high"],
                    interpretation=b.get("interpretation", "").strip(),
                    remark=b.get("remark", "").strip(),
                )
                for b in data["bands"]
            ]
        )
        if "levels" in data:
            GradeLevel.objects.filter(grading_scale=scale).exclude(
                pk__in=[lvl.pk for lvl in data["levels"]]
            ).update(grading_scale=None)
            GradeLevel.objects.filter(pk__in=[lvl.pk for lvl in data["levels"]]).update(
                grading_scale=scale
            )
        record_event(
            "academics.scale_created" if creating else "academics.scale_updated",
            actor=by,
            target=scale,
            summary=f"{scale.name} · {len(data['bands'])} grades · CA "
            f"{scale.class_score_weight}% / exam {scale.exam_weight}%",
            request=request,
        )
    return scale


def apply_to_groups(scale: GradingScale, groups) -> None:
    """Point every grade level in these stage groups at the scale (used by presets)."""
    GradeLevel.objects.filter(group__in=list(groups)).update(grading_scale=scale)


def scale_for(level: GradeLevel) -> GradingScale | None:
    return level.grading_scale or GradingScale.objects.filter(is_default=True).first()


def delete_scale(scale: GradingScale, *, by=None, request=None) -> None:
    if scale.is_default:
        raise ApiError(
            "Choose another default scale before deleting this one.", code="default_scale"
        )
    with atomic():
        GradeLevel.objects.filter(grading_scale=scale).update(grading_scale=None)
        scale.delete(by=by)
        record_event(
            "academics.scale_deleted", actor=by, target=scale, summary=scale.name, request=request
        )
