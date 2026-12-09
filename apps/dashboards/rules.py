from datetime import date, datetime, time, timedelta

FORMAL = {
    "mrs": "Madam",
    "mrs.": "Madam",
    "ms": "Madam",
    "ms.": "Madam",
    "miss": "Madam",
    "madam": "Madam",
}


def part_of_day(moment: datetime | time) -> str:
    hour = moment.hour
    return "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"


def admin_greeting(title: str, last_name: str, first_name: str) -> str:
    honorific = FORMAL.get(title.strip().lower(), title.strip())
    return f"Akwaaba, {honorific} {last_name}." if honorific else f"Akwaaba, {first_name}."


def teacher_greeting(title: str, last_name: str, first_name: str, moment) -> str:
    who = f"{title.strip()} {last_name}" if title.strip() else first_name
    return f"Good {part_of_day(moment)}, {who}."


def parent_greeting(first_name: str, moment) -> str:
    return f"Good {part_of_day(moment)}, {first_name}"


def student_greeting(first_name: str) -> str:
    return f"Hi {first_name}!"


def percent(part: float, whole: float, *, places: int = 1) -> float | None:
    if not whole:
        return None
    return round(100 * part / whole, places)


def week_of(day: date) -> tuple[date, date]:
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=6)


def plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def lessons_line(lessons: int, registers: int) -> str:
    words = {0: "no", 1: "one", 2: "two", 3: "three"}
    parts = [f"You have {plural(lessons, 'lesson')} today" if lessons else "No lessons today"]
    if registers:
        noun = "register" if registers == 1 else "registers"
        parts.append(f"{words.get(registers, registers)} {noun} to take")
    return " and ".join(parts) + "."


def next_lesson_line(lesson: dict | None, now: datetime) -> str | None:
    if lesson is None:
        return None
    starts = datetime.combine(now.date(), lesson["starts_at"], tzinfo=now.tzinfo)
    minutes = int((starts - now).total_seconds() // 60)
    who = f" with {lesson['teacher']}" if lesson.get("teacher") else ""
    where = f" in {lesson['room']}" if lesson.get("room") else ""
    if minutes <= 0:
        return f"{lesson['subject']}{who} is on now{where}."
    when = f"in {plural(minutes, 'minute')}" if minutes < 60 else f"at {starts:%H:%M}"
    return f"{lesson['subject']}{who} starts {when}{where}."


def lesson_state(starts: time, ends: time, now: time, *, first_upcoming: bool) -> str:
    if now >= ends:
        return "done"
    if now >= starts:
        return "now"
    return "next" if first_upcoming else "later"


def fee_buckets(invoices: list[tuple]) -> dict[str, int]:
    full = sum(1 for total, paid in invoices if paid >= total)
    none = sum(1 for total, paid in invoices if paid <= 0 < total)
    return {"paid_in_full": full, "part_paid": len(invoices) - full - none, "not_paid": none}
