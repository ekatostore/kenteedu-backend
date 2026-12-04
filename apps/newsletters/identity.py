"""Who a newsletter is from, how it looks, and the public addresses in it.

Two senders share everything else: a school (its newsletters live in its own database) and
KenteEdu (the platform database, the console). `scope` names the database in the public
addresses and in Resend's tags: "p" for the platform, "s<pk>" for a school.
"""

from dataclasses import dataclass
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.template.loader import render_to_string
from django.utils.html import mark_safe

from . import blocks as b

UNSUBSCRIBE = "%%unsubscribe_url%%"  # replaced per person


@dataclass(frozen=True)
class Sender:
    scope: str
    school_pk: int | None
    name: str
    reply_to: str
    colour: str
    accent: str
    logo_url: str
    footer: str  # the address and phone line

    @property
    def from_email(self) -> str:
        _, address = parseaddr(settings.NEWSLETTER_FROM_EMAIL)
        return formataddr((self.name, address))


def api_url(path: str) -> str:
    return f"{settings.API_PUBLIC_URL}/api/v1/newsletters/{path}"


def for_school(school) -> Sender:
    """school: the SchoolRoute of a request or the School of school_scope()."""
    from apps.access.services.common import school_url
    from apps.school.models import SchoolLogo, SchoolProfile

    profile = SchoolProfile.objects.filter(pk=1).first()
    name = (profile.name if profile else "") or getattr(school, "name", "") or "Your school"
    logo = SchoolLogo.objects.filter(pk=1).only("content_type", "sha256").first()
    logo_url = (
        school_url(school, f"/api/v1/school/logo/?v={logo.sha256[:10]}")
        if logo is not None and logo.content_type == "image/png"
        else ""
    )
    footer = ""
    if profile:
        from apps.core.ghana import format_ghana_phone

        place = ", ".join(
            part for part in (profile.street_address, profile.city, profile.region) if part
        )
        phone = format_ghana_phone(profile.phone) if profile.phone else ""
        footer = " · ".join(part for part in (name, place, phone) if part)
    return Sender(
        scope=f"s{school.pk}",
        school_pk=school.pk,
        name=name,
        reply_to=(profile.email if profile else "") or "",
        colour=b.colour(profile.primary_colour if profile else "", "#123B2A"),
        accent=b.colour(profile.accent_colour if profile else "", "#E3A72F"),
        logo_url=logo_url,
        footer=footer,
    )


def for_platform() -> Sender:
    footer = " · ".join(part for part in (settings.PRODUCT_NAME, settings.SUPPORT_PHONE) if part)
    return Sender(
        scope="p",
        school_pk=None,
        name=settings.PRODUCT_NAME,
        reply_to=settings.SUPPORT_EMAIL or "",
        colour="#123B2A",
        accent="#E3A72F",
        logo_url="",
        footer=footer,
    )


def current(school) -> Sender:
    return for_school(school) if school is not None else for_platform()


def image_url(sender: Sender, image_id) -> str:
    return api_url(f"images/{sender.scope}/{image_id}/")


def reason(sender: Sender, kind: str, label: str = "") -> str:
    if kind == "parent":
        return f"You’re getting this because you’re a parent or guardian at {sender.name}."
    if kind == "staff":
        return f"You’re getting this because you work at {sender.name}."
    if kind == "admin":
        school = label or "your school"
        return f"You’re getting this because you look after {school} on {settings.PRODUCT_NAME}."
    return "This is a test of a newsletter that hasn’t been sent yet."


def look(sender: Sender, content: list[dict]) -> b.Look:
    from .models import NewsletterImage

    ids = b.image_ids(content)
    images = {
        str(image.public_id): (image_url(sender, image.public_id), image.width, image.height)
        for image in NewsletterImage.objects.filter(public_id__in=ids)
    }
    return b.Look(colour=sender.colour, accent=sender.accent, images=images)


@dataclass(frozen=True)
class Rendered:
    """One newsletter drawn for one kind of reader, with UNSUBSCRIBE still to fill in."""

    subject: str
    html: str
    text: str

    def for_person(self, unsubscribe_url: str) -> tuple[str, str]:
        return (
            self.html.replace(UNSUBSCRIBE, unsubscribe_url),
            self.text.replace(UNSUBSCRIBE, unsubscribe_url),
        )


def render(
    sender: Sender, *, subject: str, preheader: str, content: list[dict], kind: str, label=""
) -> Rendered:
    drawn = look(sender, content)
    why = reason(sender, kind, label)
    sent_with = "" if sender.school_pk is None else f"Sent with {settings.PRODUCT_NAME}"
    html = render_to_string(
        "newsletters/email.html",
        {
            "subject": subject,
            "preheader": preheader,
            "sender_name": sender.name,
            "logo_url": sender.logo_url,
            "colour": sender.colour,
            "accent": sender.accent,
            "body_html": mark_safe(b.body_html(content, drawn)),  # noqa: S308 (built escaped)
            "reason": why,
            "footer": sender.footer,
            "unsubscribe_url": UNSUBSCRIBE,
            "sent_with": sent_with,
        },
    )
    text = "\n\n".join(
        part
        for part in (
            b.body_text(content),
            "—",
            why,
            sender.footer,
            f"Unsubscribe: {UNSUBSCRIBE}",
        )
        if part
    )
    return Rendered(subject=subject, html=html, text=text + "\n")
