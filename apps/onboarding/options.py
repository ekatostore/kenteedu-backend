"""Answer options for the "Request to join" form.

Values are the stable ids the website sends; labels are what people see. Mirrors the
frontend's src/features/join-request/options.ts and src/config/modules.ts — keep in step.
"""

SCHOOL_TYPES = [
    ("preschool", "Pre-school / Crèche (up to KG 2)"),
    ("basic-jhs", "Basic & JHS (KG – JHS 3)"),
    ("primary", "Primary only"),
    ("jhs", "JHS only"),
    ("shs", "Senior High School"),
    ("basic-shs", "Basic to SHS (KG – SHS 3)"),
    ("international", "International school"),
    ("other", "Other"),
]

STUDENT_BANDS = [
    ("under-200", "Under 200"),
    ("200-499", "200 – 499"),
    ("500-999", "500 – 999"),
    ("1000-1999", "1,000 – 1,999"),
    ("2000-plus", "2,000 or more"),
]

CAMPUS_COUNTS = [("1", "1"), ("2", "2"), ("3-plus", "3 or more")]

CONTACT_ROLES = [
    ("head", "Head teacher / Principal"),
    ("proprietor", "Proprietor / Owner"),
    ("administrator", "Administrator"),
    ("bursar", "Bursar / Accountant"),
    ("teacher", "Teacher"),
    ("other", "Other"),
]

PLAN_CHOICES = [
    ("term", "Term plan"),
    ("yearly", "Yearly plan"),
    ("unsure", "Not sure yet"),
]

CURRENT_SYSTEMS = [
    ("paper-excel", "Excel and paper registers"),
    ("other-software", "Another school software"),
    ("nothing", "Nothing yet"),
]

START_TERMS = [
    ("asap", "As soon as possible"),
    ("next-term", "Next term"),
    ("term-after-next", "The term after next"),
    ("next-year", "Next academic year"),
]

VISIT_REGION = "Greater Accra"

CONTACT_METHODS = [
    ("phone", "Phone call"),
    ("visit", "Visit our school"),
    ("online", "Online demo"),
]

CALL_TIMES = [
    ("morning", "Morning (8am – 12pm)"),
    ("afternoon", "Afternoon (12pm – 4pm)"),
]

# Optional modules a school can switch on (src/config/modules.ts → optionalModules).
OPTIONAL_MODULES = [
    ("fees", "Fees & payments"),
    ("library", "Library"),
    ("transport", "Transport"),
    ("hostel", "Hostel / boarding"),
    ("inventory", "Inventory & assets"),
    ("discipline", "Discipline"),
    ("health", "Health records"),
    ("documents", "Documents"),
    ("messaging", "Messaging & chat"),
    ("multi-campus", "Multi-campus"),
]
OPTIONAL_MODULE_IDS = frozenset(value for value, _ in OPTIONAL_MODULES)


def label(options: list[tuple[str, str]], value: str | None) -> str:
    return dict(options).get(value or "", value or "")
