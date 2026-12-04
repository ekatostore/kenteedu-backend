"""The rules behind "Import students" (screen 05/07). Pure Python: no database.

1. guess_mapping(): which column holds what, from the header names ("DOB" → date of birth).
2. check_rows(): every row turned into a clean record, or the problems to fix
   ("Class not found", "Missing date of birth", "Possible duplicate").
The service (apps.people.services.imports) feeds in the school's classes and students.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta

from apps.core.ghana import to_e164_ghana_phone

# What a column can be imported as. "full_name" is split into first / middle / last.
FIELDS = {
    "full_name": "Full name (split automatically)",
    "first_name": "First name",
    "middle_name": "Middle name",
    "last_name": "Last name",
    "date_of_birth": "Date of birth",
    "gender": "Gender",
    "class": "Class / section",
    "admission_number": "Admission number",
    "admission_date": "Admission date",
    "guardian_name": "Guardian name",
    "guardian_phone": "Guardian phone",
    "guardian_email": "Guardian email",
    "guardian_relationship": "Guardian relationship",
    "nationality": "Nationality",
    "religion": "Religion",
    "address": "Address",
    "previous_school": "Previous school",
    "house": "House",
    "": "Do not import",
}

# Header words → field (lower-case, letters and digits only).
_GUESSES = {
    "full_name": ("name", "fullname", "studentname", "pupilname", "student", "pupil"),
    "first_name": ("firstname", "forename", "givenname", "othernames"),
    "middle_name": ("middlename",),
    "last_name": ("lastname", "surname", "familyname"),
    "date_of_birth": ("dob", "dateofbirth", "birthdate", "birthday", "datebirth"),
    "gender": ("gender", "sex"),
    "class": ("class", "classsection", "section", "form", "grade", "stage"),
    "admission_number": ("admissionnumber", "admissionno", "admno", "studentid", "id"),
    "admission_date": ("admissiondate", "dateadmitted", "admitted", "enrolled"),
    "guardian_name": ("parent", "parentname", "guardian", "guardianname", "mother", "father"),
    "guardian_phone": (
        "parenttel",
        "parentphone",
        "guardianphone",
        "phone",
        "tel",
        "contact",
        "mobile",
        "parentcontact",
        "guardiantel",
    ),
    "guardian_email": ("parentemail", "guardianemail", "email"),
    "guardian_relationship": ("relationship", "relation"),
    "nationality": ("nationality",),
    "religion": ("religion",),
    "address": ("address", "residence", "homeaddress"),
    "previous_school": ("previousschool", "lastschool"),
    "house": ("house",),
}

RELATIONSHIPS = {
    "mother": "Mother",
    "father": "Father",
    "guardian": "Guardian",
    "grandmother": "Grandmother",
    "grandfather": "Grandfather",
    "aunt": "Aunt",
    "uncle": "Uncle",
    "sibling": "Sibling",
    "other": "Other",
}


def _key(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", plain.lower())


def guess_mapping(headers: list[str]) -> list[str]:
    """One field (or "") per column. Each field is used at most once."""
    used: set[str] = set()
    mapping = []
    for header in headers:
        key = _key(header)
        found = ""
        for name, words in _GUESSES.items():
            if name not in used and key in words:
                found = name
                break
        if found:
            used.add(found)
        mapping.append(found)
    # "Name" alongside first/last-name columns means the first name, not a full name.
    if "full_name" in used and "last_name" in used and "first_name" not in used:
        mapping = ["first_name" if m == "full_name" else m for m in mapping]
    return mapping


def split_name(full: str) -> tuple[str, str, str]:
    """'Kwame Yeboah Asante' → ('Kwame', 'Yeboah', 'Asante'); 'Asante, Kwame' too."""
    text = " ".join(full.replace(" ", " ").split())
    if "," in text:
        last, _, rest = text.partition(",")
        parts = [*rest.split(), last.strip()]
    else:
        parts = text.split()
    if not parts:
        return "", "", ""
    if len(parts) == 1:
        return parts[0], "", ""
    return parts[0], " ".join(parts[1:-1]), parts[-1]


_EXCEL_EPOCH = date(1899, 12, 30)


def parse_date(value: str) -> date | None:
    """Ghanaian order first (12/03/2015 is 12 March), ISO, '12 Mar 2015', or an Excel
    serial number (42076)."""
    text = value.strip()
    if not text:
        return None
    if re.fullmatch(r"\d{4,5}(\.\d+)?", text):
        serial = int(float(text))
        if 1 <= serial < 80000:
            return _EXCEL_EPOCH + timedelta(days=serial)
        return None
    match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T].*)?", text)
    if match:
        year, month, day = (int(g) for g in match.groups())
        return _safe_date(year, month, day)
    match = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})", text)
    if match:
        day, month, year = (int(g) for g in match.groups())
        if year < 100:
            year += 2000 if year < 50 else 1900
        return _safe_date(year, month, day)
    match = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})", text)
    if match:
        months = {
            m: i
            for i, m in enumerate(
                [
                    "jan",
                    "feb",
                    "mar",
                    "apr",
                    "may",
                    "jun",
                    "jul",
                    "aug",
                    "sep",
                    "oct",
                    "nov",
                    "dec",
                ],
                start=1,
            )
        }
        month = months.get(match.group(2)[:3].lower())
        if month:
            return _safe_date(int(match.group(3)), month, int(match.group(1)))
    return None


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_gender(value: str) -> str | None:
    key = _key(value)
    if key in {"m", "male", "boy", "b"}:
        return "male"
    if key in {"f", "female", "girl", "g"}:
        return "female"
    return None


# --- matching a class name ("P5 A", "Basic 5A", "JHS1B", "KG 2 B") --------------------------


def class_key(name: str) -> str:
    """A loose key so different ways of writing a class match: 'Primary 5A' → 'p5a'."""
    key = _key(name)
    for long, short in (
        ("primary", "p"),
        ("basic", "p"),
        ("class", "p"),
        ("nursery", "n"),
        ("kindergarten", "kg"),
        ("jhs", "jhs"),
        ("form", "shs"),
        ("shs", "shs"),
    ):
        if key.startswith(long):
            return short + key[len(long) :]
    return key


# --- checking rows ---------------------------------------------------------------------------


@dataclass
class Record:
    """One row, cleaned."""

    row: int  # 1-based, counting the header as row 1 (as Excel shows it)
    first_name: str = ""
    middle_name: str = ""
    last_name: str = ""
    date_of_birth: date | None = None
    gender: str | None = None
    class_id: int | None = None
    class_name: str = ""
    admission_number: str = ""
    admission_date: date | None = None
    guardian_name: str = ""
    guardian_phone: str | None = None
    guardian_email: str = ""
    guardian_relationship: str = "Guardian"
    extra: dict = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    duplicate_of: str = ""

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.first_name, self.middle_name, self.last_name) if p)


def check_rows(
    rows: list[list[str]],
    mapping: list[str],
    *,
    classes: dict[str, tuple[int, str]],
    existing: dict[tuple[str, date | None], str],
    admission_numbers: set[str],
) -> list[Record]:
    """rows without the header. classes: class_key → (id, name). existing: (name key,
    date of birth) → admission number of a student already in the school."""
    records = []
    seen: dict[tuple[str, date | None], int] = {}
    numbers_in_file: set[str] = set()
    for offset, row in enumerate(rows, start=2):
        values = {name: row[i].strip() for i, name in enumerate(mapping) if name and i < len(row)}
        record = Record(row=offset)
        if values.get("full_name"):
            record.first_name, record.middle_name, record.last_name = split_name(
                values["full_name"]
            )
        for part in ("first_name", "middle_name", "last_name"):
            if values.get(part):
                setattr(record, part, " ".join(values[part].split()))
        if not record.first_name or not record.last_name:
            record.problems.append("Missing first or last name")

        if "date_of_birth" in values:
            record.date_of_birth = parse_date(values["date_of_birth"])
            if values["date_of_birth"] and record.date_of_birth is None:
                record.problems.append("Date of birth not understood")
            elif record.date_of_birth is None:
                record.problems.append("Missing date of birth")
            elif not (2 <= (date.today() - record.date_of_birth).days / 365.25 <= 30):
                record.problems.append("Date of birth looks wrong")
        else:
            record.problems.append("Missing date of birth")

        record.gender = parse_gender(values.get("gender", ""))
        if record.gender is None:
            record.problems.append("Gender must be M or F")

        wanted_class = values.get("class", "")
        if wanted_class:
            match = classes.get(class_key(wanted_class))
            if match is None:
                record.problems.append("Class not found")
                record.class_name = wanted_class
            else:
                record.class_id, record.class_name = match
        else:
            record.problems.append("Missing class")

        number = values.get("admission_number", "").upper()
        if number:
            if number in admission_numbers or number in numbers_in_file:
                record.problems.append("Admission number already used")
            numbers_in_file.add(number)
            record.admission_number = number
        if values.get("admission_date"):
            record.admission_date = parse_date(values["admission_date"])
            if record.admission_date is None:
                record.problems.append("Admission date not understood")

        record.guardian_name = " ".join(values.get("guardian_name", "").split())
        phone = values.get("guardian_phone", "")
        if phone:
            record.guardian_phone = to_e164_ghana_phone(phone)
            if record.guardian_phone is None:
                record.problems.append("Guardian phone isn’t a Ghana number")
        if record.guardian_name and not record.guardian_phone and "guardian_phone" in values:
            record.problems.append("Missing guardian phone")
        record.guardian_email = values.get("guardian_email", "").lower()
        relation = _key(values.get("guardian_relationship", ""))
        record.guardian_relationship = RELATIONSHIPS.get(relation, "Guardian")
        for extra in ("nationality", "religion", "address", "previous_school", "house"):
            if values.get(extra):
                record.extra[extra] = values[extra]

        identity = (_key(record.full_name), record.date_of_birth)
        if record.first_name and identity in existing:
            record.problems.append("Possible duplicate")
            record.duplicate_of = existing[identity]
        elif record.first_name and identity in seen:
            record.problems.append(f"Same student as row {seen[identity]}")
        seen.setdefault(identity, offset)
        records.append(record)
    return records


def name_key(full_name: str) -> str:
    return _key(full_name)
