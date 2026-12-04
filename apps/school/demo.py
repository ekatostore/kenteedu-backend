"""A realistic demo school (`python manage.py seed_demo`): a Ghanaian basic school with
classes KG 1 – JHS 3, subjects, staff with sign-ins, students and their families, published
timetables, this term's registers and class scores, fees with payments, calendar events and
announcements.

Run inside the school's database (school_scope). Everything is made up and nothing reaches a
real person: phone numbers start with apps.messaging.demo.DEMO_PHONE_PREFIX and email
addresses end in @example.com, and messages to either are never sent. The same seed gives
the same school.
"""

import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.utils import timezone

from apps.messaging.demo import DEMO_EMAIL_DOMAIN, DEMO_PHONE_PREFIX

GIRLS = [
    "Abena",
    "Adwoa",
    "Akosua",
    "Akua",
    "Ama",
    "Afua",
    "Esi",
    "Efua",
    "Yaa",
    "Ekua",
    "Adjoa",
    "Araba",
    "Afia",
    "Mansa",
    "Nana",
    "Serwaa",
    "Dzifa",
    "Elikem",
    "Selorm",
    "Mawuena",
    "Naa",
    "Dede",
    "Korkor",
    "Fatima",
    "Ayishetu",
    "Zainab",
    "Sena",
    "Edinam",
    "Efia",
    "Aba",
]
BOYS = [
    "Kwabena",
    "Kwadwo",
    "Kwaku",
    "Kwame",
    "Kofi",
    "Kweku",
    "Yaw",
    "Kojo",
    "Kwasi",
    "Kobina",
    "Fiifi",
    "Ekow",
    "Nii",
    "Tetteh",
    "Nana",
    "Kwesi",
    "Selasi",
    "Elikem",
    "Edem",
    "Delali",
    "Mawuli",
    "Ibrahim",
    "Abdul",
    "Yakubu",
    "Kafui",
    "Senyo",
    "Komla",
    "Atsu",
    "Paa",
    "Yao",
]
SURNAMES = [
    "Mensah",
    "Owusu",
    "Boateng",
    "Asante",
    "Osei",
    "Agyeman",
    "Appiah",
    "Danso",
    "Amoah",
    "Ansah",
    "Addo",
    "Adjei",
    "Ofori",
    "Frimpong",
    "Asamoah",
    "Tetteh",
    "Quartey",
    "Lartey",
    "Nartey",
    "Annan",
    "Quaye",
    "Ankrah",
    "Amegah",
    "Dogbe",
    "Agbeko",
    "Mahama",
    "Abubakar",
    "Issah",
    "Yeboah",
    "Darko",
    "Acheampong",
    "Opoku",
    "Bonsu",
    "Sarpong",
    "Kyei",
    "Nkrumah",
    "Badu",
    "Gyamfi",
    "Ampofo",
    "Sackey",
]
TITLES_F, TITLES_M = ("Mrs.", "Ms.", "Madam"), ("Mr.", "Mr.", "Dr.")
STARTING_AGE = {  # age on 1 September for each level
    "KG 1": 4, "KG 2": 5, "Primary 1": 6, "Primary 2": 7, "Primary 3": 8, "Primary 4": 9,
    "Primary 5": 10, "Primary 6": 11, "JHS 1": 12, "JHS 2": 13, "JHS 3": 14,
}  # fmt: skip
FEES = {  # per term, GH₵: tuition by stage, then the items every student pays
    "kindergarten": 650,
    "primary": 850,
    "jhs": 1100,
}
EXTRAS = (("PTA dues", 50), ("Sports & culture", 40), ("ICT & library", 60))
STAGE_NAMES = {"kindergarten": "Kindergarten", "primary": "Primary", "jhs": "JHS"}


@dataclass
class Built:
    admin_email: str = ""
    logins: list[tuple[str, str]] = field(default_factory=list)  # (who, email)
    counts: dict = field(default_factory=dict)


class People:
    """Made-up names, phone numbers and email addresses, never repeated."""

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.phone = 0
        self.emails: set[str] = set()

    def name(self, gender: str) -> tuple[str, str]:
        first = self.rng.choice(GIRLS if gender == "female" else BOYS)
        return first, self.rng.choice(SURNAMES)

    def next_phone(self) -> str:
        """+233 20 000 0001, +233 20 000 0002…: E.164, all in the demo block."""
        self.phone += 1
        return f"{DEMO_PHONE_PREFIX}{self.phone:0{13 - len(DEMO_PHONE_PREFIX)}d}"

    def email(self, first: str, last: str) -> str:
        base = f"{first}.{last}".lower().replace(" ", "")
        candidate, n = f"{base}@{DEMO_EMAIL_DOMAIN}", 1
        while candidate in self.emails:
            n += 1
            candidate = f"{base}{n}@{DEMO_EMAIL_DOMAIN}"
        self.emails.add(candidate)
        return candidate


def year_dates(today: date) -> dict:
    """The academic year `today` falls in (September to July), with three terms."""
    start = today.year if today.month >= 8 else today.year - 1

    def monday(year: int, month: int, day: int) -> date:
        found = date(year, month, day)
        return found + timedelta(days=(7 - found.weekday()) % 7)

    t1 = monday(start, 9, 8)
    t2 = monday(start + 1, 1, 12)
    t3 = monday(start + 1, 4, 27)
    return {
        "name": f"{start}/{start + 1}",
        "starts_on": t1,
        "ends_on": date(start + 1, 7, 24),
        "terms": [
            {
                "name": "Term 1",
                "starts_on": t1,
                "ends_on": date(start, 12, 18),
                "break_starts_on": t1 + timedelta(weeks=6, days=2),
                "break_ends_on": t1 + timedelta(weeks=6, days=4),
            },
            {"name": "Term 2", "starts_on": t2, "ends_on": date(start + 1, 4, 9)},
            {"name": "Term 3", "starts_on": t3, "ends_on": date(start + 1, 7, 24)},
        ],
        "make_current": True,
    }


def school_days(term, until: date) -> list[date]:
    days, day = [], term.starts_on
    last = min(term.ends_on, until)
    while day <= last:
        in_break = bool(
            term.break_starts_on
            and term.break_ends_on
            and term.break_starts_on <= day <= term.break_ends_on
        )
        if day.weekday() < 5 and not in_break:
            days.append(day)
        day += timedelta(days=1)
    return days


def _user(email: str, name: str, phone: str | None, password: str):
    """A demo sign-in: email and password only. The made-up phone number stays on the staff
    or guardian record but not on the sign-in, because codes texted to it never arrive: with
    it, the head (two-step is required for School Admins) could never sign in."""
    from apps.accounts.models import User

    user = User.objects.filter(email=email).first()
    if user is None:
        user = User.objects.create_user(email, password, full_name=name, phone=None)
    return user


def _account(user, role_key: str):
    from apps.access.models import Role, SchoolAccount

    now = timezone.now()
    account, _ = SchoolAccount.objects.get_or_create(
        user=user, defaults={"role": Role.objects.get(key=role_key), "status": "active"}
    )
    SchoolAccount.objects.filter(pk=account.pk).update(
        status="active", password_changed_at=now, last_active_at=now
    )
    return account


def build(school, *, students: int = 420, password: str, seed: int = 2026, today=None) -> Built:
    from apps.academics.models import GradeLevel, GradingScale, SchoolClass, Term
    from apps.academics.services import grading, structure, subjects, years
    from apps.people.models import Staff
    from apps.school.models import SchoolProfile, SetupProgress

    rng = random.Random(seed)  # noqa: S311 (made-up data, the same each time)
    people = People(rng)
    today = today or timezone.localdate()
    built = Built()

    # The school and its year ------------------------------------------------------------
    SchoolProfile.objects.filter(pk=1).update(
        name=school.name,
        short_name="AKW",
        motto="Knowledge, discipline, service",
        school_type="basic",
        ownership="private",
        region="Greater Accra",
        city="Accra",
        street_address="12 Liberation Road, Airport Residential",
        digital_address="GA-123-4567",
        email=f"office@{DEMO_EMAIL_DOMAIN}",
        phone=people.next_phone(),
    )
    year = years.save_year(year_dates(today))
    if not GradingScale.objects.exists():
        for key in ("ges_basic", "kg_descriptive"):
            data = grading.preset(key)
            scale = grading.save_scale(data)
            grading.apply_to_groups(scale, data["groups"])
    if not SchoolClass.objects.exists():
        structure.apply_template("ghana_basic")
    structure.save_departments(
        ["Mathematics", "Languages", "Science", "Social Sciences", "ICT", "Creative Arts",
         "Physical Education"]
    )  # fmt: skip
    subjects.apply_template("ghana_basic")
    classes = list(
        SchoolClass.objects.select_related("level").order_by("level__position", "section")
    )
    terms = list(Term.objects.filter(year=year).order_by("number"))
    term = next((t for t in terms if t.starts_on <= today <= t.ends_on), None) or next(
        (t for t in reversed(terms) if t.starts_on <= today), terms[0]
    )

    # Staff ----------------------------------------------------------------------------------
    head = _staff(
        people, "female", "school_admin", password, position="Head of School", title="Mrs."
    )
    built.admin_email = head.account.user.email
    built.logins.append(("Head of School (School Admin)", head.account.user.email))
    bursar = _staff(people, "male", "accountant", password, position="Bursar", teaching=False)
    built.logins.append(("Bursar (Accountant)", bursar.account.user.email))
    teachers = []
    for school_class in classes:
        teacher = _staff(people, rng.choice(("female", "male")), "teacher", password)
        school_class.class_teacher = teacher.account
        school_class.room = f"Room {len(teachers) + 1}"
        school_class.save(update_fields=["class_teacher", "room", "updated_at"])
        teachers.append((school_class, teacher))
    built.logins.append(("A class teacher (Teacher)", teachers[-1][1].account.user.email))
    _assign_teachers(people, rng, teachers, password)

    # Students and families -------------------------------------------------------------------
    enrolled = _students(people, rng, classes, year, students)
    parent = _parent_accounts(rng, enrolled, password)
    if parent:
        built.logins.append(("A parent (Parent)", parent))

    # Timetables, registers, scores, fees, news --------------------------------------------------
    built.counts["timetables"] = _timetables(classes, term)
    built.counts["registers"] = _registers(rng, teachers, term, today)
    built.counts["scores"] = _scores(rng, classes, term, head.account.user, today)
    built.counts.update(_fees(school, rng, term, today, bursar.account.user))
    _calendar(term, head.account.user)
    _announcements(school, head.account)

    progress = SetupProgress.load()
    progress.completed_steps = list(SetupProgress.STEPS)
    progress.launched_at = progress.launched_at or timezone.now()
    progress.launched_by = head.account.user
    progress.team = []
    progress.save()
    built.counts["students"] = len(enrolled)
    built.counts["classes"] = len(classes)
    built.counts["staff"] = Staff.objects.count()
    built.counts["levels"] = GradeLevel.objects.count()
    return built


@dataclass
class StaffMember:
    staff: object
    account: object


def _staff(people, gender, role_key, password, *, position="Teacher", title="", teaching=True):
    from apps.people.models import Staff
    from apps.people.services.numbers import next_staff_id

    first, last = people.name(gender)
    title = title or (TITLES_F[0] if gender == "female" else TITLES_M[0])
    phone = people.next_phone()
    email = people.email(first, last)
    user = _user(email, f"{first} {last}", phone, password)
    account = _account(user, role_key)
    staff = Staff.objects.create(
        staff_id=next_staff_id(),
        title=title,
        first_name=first,
        last_name=last,
        gender=gender,
        phone=phone,
        email=email,
        staff_type="teaching" if teaching else "non_teaching",
        position=position,
        date_joined=date(2019 + people.rng.randrange(6), 9, 1),
        qualification=people.rng.choice(
            ("B.Ed. Basic Education", "Diploma in Education", "B.Sc. Mathematics", "B.A. English")
        ),
        account=account,
    )
    return StaffMember(staff, account)


def _assign_teachers(people, rng, teachers, password) -> None:
    """Class teachers teach their own class (KG and primary); at JHS each subject has a
    specialist who teaches it in every JHS class."""
    from apps.academics.models import ClassSubject

    specialists: dict[int, object] = {}
    for school_class, teacher in teachers:
        rows = ClassSubject.objects.filter(school_class=school_class).select_related("subject")
        for row in rows:
            if school_class.level.group == "jhs":
                if row.subject_id not in specialists:
                    specialists[row.subject_id] = _staff(
                        people, rng.choice(("female", "male")), "teacher", password,
                        position=f"{row.subject.name} teacher",
                    ).staff  # fmt: skip
                row.teacher = specialists[row.subject_id]
            else:
                row.teacher = teacher.staff
            row.save(update_fields=["teacher", "updated_at"])


def _students(people, rng, classes, year, total: int) -> list:
    from apps.people.models import Enrollment, Guardian, Student, StudentGuardian
    from apps.people.services.numbers import next_admission_number

    weights = [c.capacity for c in classes]
    per_class = [max(1, round(total * w / sum(weights))) for w in weights]
    enrolled, families = [], []
    start_year = year.starts_on.year
    for school_class, count in zip(classes, per_class, strict=True):
        age = STARTING_AGE.get(school_class.level.name, 10)
        for _ in range(count):
            gender = rng.choice(("female", "male"))
            first, _surname = people.name(gender)
            family = rng.choice(families) if families and rng.random() < 0.18 else None
            if family is None:
                mother_first, surname = people.name("female")
                guardian = Guardian.objects.create(
                    full_name=f"{mother_first} {surname}",
                    phone=people.next_phone(),
                    email=people.email(mother_first, surname) if rng.random() < 0.6 else "",
                    occupation=rng.choice(
                        (
                            "Trader",
                            "Nurse",
                            "Teacher",
                            "Banker",
                            "Engineer",
                            "Farmer",
                            "Civil servant",
                        )
                    ),
                )
                family = (guardian, surname)
                families.append(family)
            guardian, surname = family
            born = date(start_year - age, rng.randrange(1, 13), rng.randrange(1, 28))
            student = Student.objects.create(
                admission_number=next_admission_number(start_year),
                first_name=first,
                last_name=surname,
                gender=gender,
                date_of_birth=born,
                admission_date=year.starts_on - timedelta(days=365 * rng.randrange(0, 4)),
                religion=rng.choice(("Christian", "Christian", "Muslim")),
                home_languages=rng.choice(
                    ("Twi, English", "Ga, English", "Ewe, English", "Fante, English")
                ),
                house=rng.choice(("Aggrey", "Nkrumah", "Yaa Asantewaa", "Casely-Hayford")),
            )
            Enrollment.objects.create(
                student=student, year=year, school_class=school_class, enrolled_on=year.starts_on
            )
            StudentGuardian.objects.create(
                student=student,
                guardian=guardian,
                relationship="Mother",
                is_primary=True,
            )
            enrolled.append((student, school_class))
    return enrolled


def _parent_accounts(rng, enrolled, password) -> str:
    """Five families get the parent app; returns one parent's sign-in email."""
    from apps.people.models import Guardian

    chosen = ""
    guardians = list(
        Guardian.objects.exclude(email="").filter(child_links__isnull=False).distinct()[:5]
    )
    for guardian in guardians:
        user = _user(guardian.email, guardian.full_name, guardian.phone, password)
        guardian.account = _account(user, "parent")
        guardian.save(update_fields=["account", "updated_at"])
        chosen = chosen or guardian.email
    return chosen


def _timetables(classes, term) -> int:
    from apps.core.errors import ApiError
    from apps.timetable import services as timetable

    timetable.school_day()
    published = 0
    for school_class in classes:
        draft = timetable.draft_for(school_class, term)
        timetable.auto_fill(draft)
        try:
            timetable.publish(draft)
            published += 1
        except ApiError:
            pass  # a clash auto-fill couldn't avoid: left as a draft to fix by hand
    return published


def _registers(rng, teachers, term, today) -> int:
    from apps.attendance.models import Mark, Register
    from apps.people.models import Enrollment

    days = school_days(term, today - timedelta(days=1))[-30:]
    made = 0
    for school_class, teacher in teachers:
        roster = list(
            Enrollment.objects.filter(school_class=school_class, left_on__isnull=True).values_list(
                "student_id", flat=True
            )
        )
        often_away = set(rng.sample(roster, k=min(len(roster), max(1, len(roster) // 12))))
        for day in days:
            register = Register.objects.create(
                school_class=school_class,
                date=day,
                session="morning",
                term=term,
                status=Register.Status.SUBMITTED,
                taken_by=teacher.account.user,
                submitted_at=timezone.make_aware(datetime.combine(day, time(8, 5))),
            )
            marks = []
            for student_id in roster:
                roll = rng.random() - (0.12 if student_id in often_away else 0)
                status = (
                    "absent"
                    if roll < 0.04
                    else "late"
                    if roll < 0.07
                    else "excused"
                    if roll < 0.08
                    else "present"
                )
                marks.append(Mark(register=register, student_id=student_id, status=status))
            Mark.objects.bulk_create(marks)
            made += 1
    return made


def _scores(rng, classes, term, by, today) -> int:
    from apps.academics.models import ClassSubject
    from apps.exams.models import Assessment, Score
    from apps.people.models import Enrollment

    if today < term.starts_on + timedelta(weeks=3):
        return 0
    tests = [
        Assessment.objects.create(
            name=name,
            kind=kind,
            term=term,
            component="class",
            max_score=Decimal(top),
            starts_on=term.starts_on + timedelta(weeks=weeks),
            created_by=by,
        )
        for name, kind, top, weeks in (
            ("Class test 1", "class_test", 20, 3),
            ("Project work", "project", 10, 5),
        )
        if term.starts_on + timedelta(weeks=weeks) <= today
    ]
    for test in tests:
        test.classes.set(classes)
    made = 0
    for school_class in classes:
        students = list(
            Enrollment.objects.filter(school_class=school_class, left_on__isnull=True).values_list(
                "student_id", flat=True
            )
        )
        ability = {s: rng.uniform(0.45, 0.95) for s in students}
        rows = []
        for assignment in ClassSubject.objects.filter(school_class=school_class):
            for test in tests:
                for student_id in students:
                    share = min(max(rng.gauss(ability[student_id], 0.1), 0.1), 1.0)
                    rows.append(
                        Score(
                            assessment=test,
                            student_id=student_id,
                            subject_id=assignment.subject_id,
                            value=(test.max_score * Decimal(str(round(share, 2)))).quantize(
                                Decimal("1")
                            ),
                            entered_by=by,
                        )
                    )
        Score.objects.bulk_create(rows, batch_size=1000)
        made += len(rows)
    return made


def _fees(school, rng, term, today, by) -> dict:
    from apps.academics.models import GradeLevel
    from apps.fees.models import FeeItem, FeeStructure, Invoice, Payment
    from apps.fees.services import common, invoices

    for group, tuition in FEES.items():
        levels = list(GradeLevel.objects.filter(group=group))
        if not levels:
            continue
        structure = FeeStructure.objects.create(
            name=f"{term.name} fees · {STAGE_NAMES[group]}",
            term=term,
            due_on=term.starts_on + timedelta(days=21),
            status=FeeStructure.Status.ACTIVE,
        )
        structure.levels.set(levels)
        FeeItem.objects.create(structure=structure, name="Tuition", amount=tuition, is_tuition=True)
        for position, (name, amount) in enumerate(EXTRAS, start=1):
            FeeItem.objects.create(structure=structure, name=name, amount=amount, position=position)
    made = invoices.generate(school, term, send=False)
    if today < term.starts_on:
        return {"invoices": made["created"], "payments": 0}
    paid = 0
    for invoice in Invoice.objects.filter(term=term, state=Invoice.State.ISSUED):
        roll = rng.random()
        if roll > 0.82 or invoice.total <= 0:
            continue  # owing everything
        amount = invoice.total if roll < 0.62 else (invoice.total / 2).quantize(Decimal("1"))
        latest = max(min(today, term.ends_on), term.starts_on)
        momo = rng.random() < 0.55
        Payment.objects.create(
            receipt_number=common.receipt_number(),
            invoice=invoice,
            student=invoice.student,
            amount=amount,
            paid_on=term.starts_on
            + timedelta(days=rng.randrange(0, max((latest - term.starts_on).days, 1))),
            method="momo" if momo else "cash",
            network=rng.choice(("mtn", "telecel", "airteltigo")) if momo else "",
            reference=f"DEMO{rng.randrange(10**9, 10**10)}" if momo else "",
            received_by=by,
        )
        invoices.recompute(invoice)
        paid += 1
    return {"invoices": made["created"], "payments": paid}


def _calendar(term, by) -> None:
    from apps.academics.models import CalendarEvent

    for title, days, audience, note in (
        ("PTA general meeting", 16, "parents", "Assembly hall, 9:00. All parents welcome."),
        ("Inter-house sports", 38, "everyone", "Bring water and a hat."),
        ("Staff development day", 52, "staff", "No classes for students."),
        ("Speech and prize-giving day", 74, "everyone", "Guest of honour: the District Director."),
    ):
        day = term.starts_on + timedelta(days=days)
        if day <= term.ends_on:
            CalendarEvent.objects.create(
                title=title, starts_on=day, audience=audience, note=note, created_by=by
            )


def _announcements(school, account) -> None:
    from apps.communication.services import announcements

    for title, body, audience in (
        (
            "Welcome back!",
            "Term has started. Please make sure your ward’s fees are paid by the due date and "
            "that they come to school in full uniform.",
            "everyone",
        ),
        (
            "PTA meeting",
            "Our first PTA meeting of the term is coming up. We’ll share the plans for the "
            "new library and the inter-house sports.",
            "parents",
        ),
        (
            "Lesson notes",
            "Lesson notes for next week are due on Friday. Thank you, team.",
            "staff",
        ),
    ):
        announcements.save(
            {
                "title": title,
                "body": body,
                "audience": audience,
                "channels": ["app"],
                "delivery": "now",
            },
            account=account,
            school=school,
        )
