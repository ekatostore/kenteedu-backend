"""Communication rules with no database: template placeholders and their defaults,
announcement audiences, SMS cost, who may message whom, and the chat's rules (C1). Tested in
tests/test_rules.py."""

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta

AUDIENCES = {
    "everyone": "Everyone",
    "staff": "All staff",
    "parents": "All parents",
    "students": "Students",
    "classes": "Specific classes",
    # G4: "Message guardians" on the Students list. The office only.
    "guardians": "Guardians of chosen students",
}
CHANNELS = {"app": "In-app & push notification", "sms": "SMS", "email": "Email"}

PLACEHOLDERS = {
    "student_first_name": "Yaw",
    "student_name": "Yaw Darko",
    "class": "JHS 2B",
    "date": "23 Nov 2026",
    "term": "Term 1",
    "guardian_name": "Ama Darko",
    "school_name": "Northbridge Academy",
    "school_phone": "030 222 4580",
    "portal_link": "https://northbridge.kenteedu.com",
    "amount": "GHS 450.00",
    "balance": "GHS 0.00",
    "receipt_number": "RC-2026-1192",
    "invoice_number": "INV-2026-2611",
    "due_date": "4 Dec 2026",
    "next_class": "JHS 3B",
    "year": "2027/28",
}


@dataclass(frozen=True)
class Trigger:
    name: str
    sent_when: str
    placeholders: tuple[str, ...]
    sms: str
    email_subject: str
    email_text: str
    app: str
    channels: tuple[str, ...]
    module: str | None = None  # shown only while this optional module is on


_SCHOOL = ("school_name", "school_phone")
TRIGGERS: dict[str, Trigger] = {
    "student_absent": Trigger(
        "Student absent",
        "A student is marked absent in the morning register",
        ("student_first_name", "student_name", "class", "date", *_SCHOOL),
        "Dear parent, {student_first_name} ({class}) was marked absent on {date}. Please call "
        "{school_phone} if this is unexpected. - {school_name}",
        "{student_first_name} was marked absent on {date}",
        "Dear parent,\n\n{student_name} ({class}) was marked absent on {date}. Please call "
        "{school_phone} if this is unexpected.\n\n{school_name}",
        "{student_first_name} was marked absent on {date}.",
        ("sms", "email", "app"),
    ),
    "report_card_ready": Trigger(
        "Report card ready",
        "A class's report cards are published to parents",
        ("student_first_name", "student_name", "class", "term", "portal_link", *_SCHOOL),
        "{school_name}: {student_first_name}'s {term} report card is ready. Sign in to the "
        "parent portal to see it: {portal_link}",
        "{student_first_name}'s {term} report card is ready",
        "Dear parent,\n\n{student_name}'s {term} report card is ready. Sign in to the parent "
        "portal to see it: {portal_link}\n\n{school_name}",
        "{student_first_name}'s {term} report card is ready.",
        ("sms", "email", "app"),
    ),
    # Year-end promotion (05/08). Students repeating a year get no automatic message: the
    # school speaks to those families itself.
    "student_promoted": Trigger(
        "Student promoted",
        "Year-end promotion moves a student to their next class (if the school chooses)",
        ("student_first_name", "student_name", "class", "next_class", "year", *_SCHOOL),
        "{school_name}: {student_first_name} has been promoted to {next_class} for {year}. "
        "Congratulations, and see you next term!",
        "{student_first_name} has been promoted to {next_class}",
        "Dear parent,\n\n{student_name} has been promoted from {class} to {next_class} for "
        "{year}. Congratulations!\n\n{school_name}",
        "{student_first_name} has been promoted to {next_class} for {year}.",
        ("sms",),
    ),
    "student_graduated": Trigger(
        "Student graduated",
        "Year-end promotion graduates a student from the top class (if the school chooses)",
        ("student_first_name", "student_name", "class", "year", *_SCHOOL),
        "{school_name}: Congratulations! {student_first_name} has completed {class} and "
        "graduated. Thank you for being part of our school.",
        "Congratulations: {student_first_name} has graduated",
        "Dear parent,\n\n{student_name} has completed {class} and graduated. Thank you for "
        "being part of our school.\n\n{school_name}",
        "{student_first_name} has graduated. Congratulations!",
        ("sms",),
    ),
}
_FEES = (
    "student_first_name",
    "student_name",
    "class",
    "term",
    "invoice_number",
    "balance",
    "due_date",
    *_SCHOOL,
)
TRIGGERS.update(
    {
        "payment_received": Trigger(
            "Payment received",
            "A payment is recorded (the receipt)",
            (*_FEES, "amount", "receipt_number", "date"),
            "{school_name}: we received {amount} for {student_first_name} ({term}). Receipt "
            "{receipt_number}. Balance now {balance}. Thank you.",
            "Receipt {receipt_number} · {amount} for {student_first_name}",
            "Dear parent,\n\nWe received {amount} for {student_name} ({class}, {term}) on {date}."
            "\nReceipt: {receipt_number}\nBalance now: {balance}\n\nThank you.\n{school_name}",
            "Payment received · {amount} for {student_first_name}",
            ("sms", "email", "app"),
            module="fees",
        ),
        "fee_reminder": Trigger(
            "Fee reminder",
            "Someone sends reminders to guardians who owe fees",
            _FEES,
            "{school_name}: {student_first_name}'s {term} fees balance is {balance} (due "
            "{due_date}). Please pay or call {school_phone}. Thank you.",
            "{student_first_name}'s {term} fees: {balance} outstanding",
            "Dear parent,\n\n{student_name}'s {term} fees balance is {balance} (invoice "
            "{invoice_number}, due {due_date}).\nPlease pay at the school, or call {school_phone} "
            "to agree a payment plan.\n\n{school_name}",
            "{student_first_name}'s {term} fees balance is {balance}.",
            ("sms",),
            module="fees",
        ),
        "invoice_issued": Trigger(
            "Term invoice",
            "Term invoices are generated and sent",
            (*_FEES, "portal_link"),
            "{school_name}: {student_first_name}'s {term} fees are {balance}, due {due_date} "
            "(invoice {invoice_number}). Thank you.",
            "{student_first_name}'s {term} fees: {balance}",
            "Dear parent,\n\n{student_name}'s {term} invoice ({invoice_number}) is {balance}, "
            "due {due_date}. You can see the details in the parent portal: {portal_link}"
            "\n\n{school_name}",
            "{student_first_name}'s {term} invoice is ready: {balance}.",
            ("sms", "email", "app"),
            module="fees",
        ),
    }
)
MANUAL_PLACEHOLDERS = ("school_name", "school_phone", "portal_link", "date")

_TOKEN = re.compile(r"\{([a-z_]+)\}")


def placeholders_in(text: str) -> list[str]:
    return _TOKEN.findall(text or "")


def unknown_placeholders(text: str, allowed) -> list[str]:
    return sorted({name for name in placeholders_in(text) if name not in allowed})


def render(text: str, values: dict) -> str:
    """Fill {placeholders}; anything not given stays as typed (never a crash)."""
    return _TOKEN.sub(lambda m: str(values.get(m.group(1), m.group(0))), text or "")


def sms_info(text: str) -> dict:
    """ "148 / 160 characters · 1 SMS" (after the plain-character swap Arkesel gets)."""
    from apps.messaging.gsm import sms_length, to_gsm

    length = sms_length(to_gsm(text or ""))
    limit = 160 if length.encoding == "GSM-7" else 70
    if length.parts > 1:
        limit = (153 if length.encoding == "GSM-7" else 67) * length.parts
    return {
        "characters": length.characters,
        "limit": limit,
        "parts": length.parts,
        "encoding": length.encoding,
    }


def preview(text: str) -> str:
    return render(text, PLACEHOLDERS)


# --- announcements ------------------------------------------------------------------------------


def credits(recipients_with_phone: int, parts: int) -> int:
    """Arkesel charges per SMS part per number."""
    return recipients_with_phone * max(parts, 1)


def channel_problems(channels: list[str], *, whole_school: bool) -> list[str]:
    problems = []
    if not channels:
        problems.append("Choose at least one channel.")
    if any(c not in CHANNELS for c in channels):
        problems.append("Unknown channel.")
    if not whole_school and set(channels) & {"sms", "email"}:
        problems.append("SMS and email announcements are sent by the office or an admin.")
    return problems


# --- messages -----------------------------------------------------------------------------------


def pair_key(a: int, b: int) -> str:
    low, high = sorted((a, b))
    return f"{low}:{high}"


def may_message(sender_kind: str, recipient_kind: str, *, linked: bool) -> bool:
    """Staff message anyone. Parents message staff (their children's teachers and the office:
    linked=True when the staff member teaches or leads one of their children's classes, or
    sees the whole school). Students message their teachers. Parents never message parents."""
    if sender_kind == "staff":
        return True
    if recipient_kind != "staff":
        return False
    return linked


def snippet(text: str, length: int = 60) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


# --- chat (C1) ----------------------------------------------------------------------------------

# The eight reactions, in the order the picker shows them.
REACTIONS = ("👍", "❤️", "😂", "😮", "😢", "🙏", "👏", "✅")
EDIT_WINDOW = timedelta(minutes=15)
DELETE_WINDOW = timedelta(hours=24)
QUIET_START = time(21, 0)
QUIET_END = time(6, 0)
RETENTION_DAYS = 730  # two years
RETENTION_CHOICES = (0, 180, 365, 730, 1095, 1825)  # 0: keep everything
MUTE_FOR = {"8h": timedelta(hours=8), "week": timedelta(days=7), "always": timedelta(days=36500)}
VOICE_MAX_SECONDS = 120
VOICE_MAX_BYTES = 2 * 1024 * 1024
ONLINE_SECONDS = 70  # a ping every 25 s keeps someone online
FORWARD_MAX = 5  # conversations at once

_LINK = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def needs_request(sender_kind: str, recipient_kind: str) -> bool:
    """A family's first message to a member of staff waits as a request until accepted."""
    return sender_kind in ("parent", "student") and recipient_kind == "staff"


def in_quiet_hours(now: time, start: time, end: time) -> bool:
    """Quiet hours may run past midnight (21:00–06:00) or not (13:00–14:00)."""
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


def may_edit(*, mine: bool, sent_at: datetime, now: datetime, deleted: bool, system: bool) -> bool:
    return mine and not deleted and not system and now - sent_at <= EDIT_WINDOW


def may_delete(
    *, mine: bool, group_admin: bool, sent_at: datetime, now: datetime, deleted: bool, system: bool
) -> bool:
    """Your own messages for 24 hours; a group's admins can remove any message in it."""
    if deleted or system:
        return False
    return group_admin or (mine and now - sent_at <= DELETE_WINDOW)


def first_link(text: str) -> str | None:
    found = _LINK.search(text or "")
    if found is None:
        return None
    return found.group(0).rstrip(".,;:!?)]}")


def receipt(sent_at: datetime, others: list[tuple[datetime | None, datetime | None, bool]]) -> dict:
    """The ticks on a message you sent. others: each other person's (delivered_at,
    last_read_at, shares read receipts). Read only counts people who share it."""
    if not others:
        return {"state": "sent", "read": 0, "of": 0}
    delivered = sum(
        1
        for got, read, _ in others
        if (got is not None and got >= sent_at) or (read is not None and read >= sent_at)
    )
    read = sum(1 for _, seen, shares in others if shares and seen is not None and seen >= sent_at)
    if read == len(others):
        state = "read"
    elif delivered == len(others):
        state = "delivered"
    else:
        state = "sent"
    return {"state": state, "read": read, "of": len(others)}
