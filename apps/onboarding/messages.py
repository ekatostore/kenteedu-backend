"""Wording for the confirmation SMS and emails. Pure Python, so it's easy to test.

The sentences match the website's "Request received" screen
(src/features/join-request/components/success-panel.tsx), so people read the same promise
on screen, by SMS and by email.
"""

from datetime import date
from typing import Protocol

from apps.core.ghana import format_ghana_phone, format_long_date, format_short_date


class RequestLike(Protocol):
    reference: str
    school_name: str
    contact_name: str
    contact_phone: str
    contact_email: str
    contact_method: str
    preferred_date: date | None
    preferred_time: str


_TIME_OF_DAY = {"morning": "morning", "afternoon": "afternoon"}


def _when(request: RequestLike, *, short: bool) -> str:
    if request.preferred_date is None:
        return "within one working day"
    formatted = (format_short_date if short else format_long_date)(request.preferred_date)
    time = _TIME_OF_DAY.get(request.preferred_time, request.preferred_time)
    return f"on {formatted}, in the {time}"


def next_contact_sentence(request: RequestLike) -> str:
    """'will call you on 024 813 5520 on Tuesday 1 December, in the morning'"""
    phone = format_ghana_phone(request.contact_phone)
    when = _when(request, short=False)
    if request.contact_method == "visit":
        return f"will call you on {phone} {when} to arrange a visit to your school"
    if request.contact_method == "online":
        return f"will email {request.contact_email} {when} with a link for your online demo"
    return f"will call you on {phone} {when}"


def time_of_day_phrase(label: str) -> str:
    """'Morning (8am – 12pm)' → 'morning (8am – 12pm)', for the middle of a sentence."""
    return label[:1].lower() + label[1:] if label else label


def campuses_phrase(campuses: str) -> str:
    """'1' → '1 campus', '2' → '2 campuses', '3-plus' → '3 or more campuses'."""
    if campuses == "1":
        return "1 campus"
    if campuses == "3-plus":
        return "3 or more campuses"
    return f"{campuses} campuses"


def first_name(full_name: str) -> str:
    parts = full_name.split()
    if not parts:
        return ""
    # "Mrs. Josephine Ankrah" → "Mrs. Ankrah" reads better than "Mrs.".
    if parts[0].rstrip(".").lower() in {"mr", "mrs", "ms", "miss", "dr", "rev", "prof"}:
        return f"{parts[0]} {parts[-1]}" if len(parts) > 1 else parts[0]
    return parts[0]


def confirmation_sms(request: RequestLike, *, product_name: str) -> str:
    """Kept in GSM-7 (straight quotes, no ₵) and, for typical school names, one SMS."""
    if request.preferred_date is None:
        when = "within 1 working day"
    else:
        time = _TIME_OF_DAY.get(request.preferred_time, request.preferred_time)
        when = f"on {format_short_date(request.preferred_date)} ({time})"
    if request.contact_method == "visit":
        next_step = f"We'll call you {when} to plan a visit."
    elif request.contact_method == "online":
        next_step = f"We'll email your demo link {when}."
    else:
        next_step = f"We'll call you {when}."
    return (
        f"{product_name}: Thank you, {first_name(request.contact_name)}. Request received for "
        f"{request.school_name}, ref {request.reference}. {next_step}"
    )


def demo_sms(*, product_name: str, school_name: str, method: str, starts_at, host_name: str) -> str:
    """'KenteEdu: Your online demo for Accra Grace Academy is on Thu 3 Dec at 09:30 with
    Efua Mensah. We'll send the link by email.'"""
    when = f"{format_short_date(starts_at.date())} at {starts_at:%H:%M}"
    what = {"phone": "call", "online": "online demo", "visit": "school visit"}.get(method, "demo")
    tail = " We'll send the link by email." if method == "online" else ""
    return f"{product_name}: Your {what} for {school_name} is on {when} with {host_name}.{tail}"
