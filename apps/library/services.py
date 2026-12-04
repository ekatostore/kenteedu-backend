"""Library: the catalogue (books and their numbered copies), lending and returns at the
desk, renewals, lost or damaged copies (charged on the student's fees invoice), overdue
reminders, and the settings.

Who does what:
- The librarian and admins (roles that can create library records) keep the catalogue and
  work the desk; they see every loan.
- Everyone with the library's view permission searches the catalogue. Staff see the loans
  of the books they borrowed, parents their children's, students their own.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.campuses.services import limit_people, limit_staff, limit_students
from apps.core.errors import ApiError, Conflict
from apps.people.models import Staff, Student
from apps.people.services.scope import students_for
from apps.tenancy.context import atomic

from .models import Book, Copy, LibrarySettings, Loan

BOOK_FIELDS = (
    "title",
    "authors",
    "isbn",
    "publisher",
    "year",
    "category",
    "subject",
    "shelf",
    "notes",
)
MAX_COPIES_AT_ONCE = 200


def denied(message: str) -> ApiError:
    return ApiError(message, code="permission_denied", status=403)


def short(day: date) -> str:
    return f"{day.day} {day:%b}"


def desk(account) -> bool:
    """The librarian and admins: they keep the catalogue and lend books."""
    return "create" in account.permission_map().get("library", [])


# --- the catalogue -----------------------------------------------------------------------------


def _numbers(count: int, settings: LibrarySettings) -> list[str]:
    """The next `count` accession numbers (LIB-00001…), skipping any already taken."""
    found, number = [], settings.next_number
    taken = set(Copy.objects.values_list("accession_number", flat=True))
    while len(found) < count:
        candidate = f"{settings.prefix}{number:05d}"
        number += 1
        if candidate not in taken:
            found.append(candidate)
    settings.next_number = number
    settings.save(update_fields=["next_number", "updated_at"])
    return found


def add_copies(book: Book, *, count: int = 0, numbers=None, acquired_on=None, account=None):
    """Copies numbered automatically (`count`) or with the numbers on their labels."""
    numbers = [n.strip().upper() for n in (numbers or []) if n.strip()]
    if not numbers and not 1 <= count <= MAX_COPIES_AT_ONCE:
        raise ApiError(
            f"Add from 1 to {MAX_COPIES_AT_ONCE} copies at a time.",
            code="invalid",
            extra={"copies": ["How many copies?"]},
        )
    if len(set(numbers)) != len(numbers):
        raise ApiError("The same number is listed twice.", code="invalid")
    clash = list(
        Copy.objects.filter(accession_number__in=numbers).values_list("accession_number", flat=True)
    )
    if clash:
        raise Conflict(
            f"Already in the library: {', '.join(sorted(clash))}.",
            code="duplicate",
            extra={"numbers": [f"Already used: {', '.join(sorted(clash))}"]},
        )
    with atomic():
        if not numbers:
            numbers = _numbers(count, LibrarySettings.current())
        made = Copy.objects.bulk_create(
            [Copy(book=book, accession_number=n, acquired_on=acquired_on) for n in numbers]
        )
        if account is not None:
            record_event(
                "library.copies_added",
                actor=account.user,
                target=book,
                summary=f"{book.title} · {len(made)} copies",
            )
    return made


def save_book(data: dict, *, book: Book | None = None, account, request=None) -> Book:
    if not desk(account):
        raise denied("The librarian keeps the catalogue.")
    title = data.get("title", book.title if book else "").strip()
    if not title:
        raise ApiError("Give the title.", code="invalid", extra={"title": ["Required."]})
    with atomic():
        new = book is None
        book = book or Book()
        for key in BOOK_FIELDS:
            if key in data:
                value = data[key]
                setattr(book, key, value.strip() if isinstance(value, str) else value)
        book.save()
        if new and (data.get("copies") or data.get("numbers")):
            add_copies(
                book,
                count=data.get("copies") or 0,
                numbers=data.get("numbers"),
                acquired_on=data.get("acquired_on"),
            )
        record_event(
            "library.book_saved",
            actor=account.user,
            target=book,
            summary=book.title,
            request=request,
        )
    return book


def delete_book(book: Book, *, account, request=None) -> None:
    if not desk(account):
        raise denied("The librarian keeps the catalogue.")
    if Loan.objects.filter(copy__book=book).exists():
        raise Conflict(
            "This book has been lent before, so it stays on record. Withdraw its copies instead.",
            code="has_loans",
        )
    with atomic():
        for copy in book.copies.all():
            copy.delete(by=account.user)
        book.delete(by=account.user)
        record_event(
            "library.book_deleted",
            actor=account.user,
            target=book,
            summary=book.title,
            request=request,
        )


def change_copy(copy: Copy, data: dict, *, account, request=None) -> Copy:
    if not desk(account):
        raise denied("The librarian keeps the catalogue.")
    status = data.get("status")
    if status == Copy.Status.ON_LOAN or (
        copy.status == Copy.Status.ON_LOAN and status and status != copy.status
    ):
        raise Conflict("Lend or return a copy at the desk; its loan follows.", code="copy_on_loan")
    with atomic():
        if status:
            copy.status = status
        if "condition" in data:
            copy.condition = data["condition"].strip()
        copy.save()
        record_event(
            "library.copy_changed",
            actor=account.user,
            target=copy,
            summary=f"{copy.accession_number} · {copy.get_status_display()}",
            request=request,
        )
    return copy


def find_copy(number: str) -> Copy | None:
    return (
        Copy.objects.select_related("book").filter(accession_number__iexact=number.strip()).first()
    )


def availability(books) -> dict:
    """book pk → (copies, available)."""
    rows = (
        Copy.objects.filter(book__in=books)
        .exclude(status=Copy.Status.WITHDRAWN)
        .values("book_id")
        .annotate(total=Count("pk"), free=Count("pk", filter=Q(status=Copy.Status.AVAILABLE)))
    )
    return {r["book_id"]: (r["total"], r["free"]) for r in rows}


# --- borrowers ------------------------------------------------------------------------------


def limits(kind: str, settings: LibrarySettings) -> tuple[int, int]:
    if kind == "staff":
        return settings.staff_limit, settings.staff_days
    return settings.student_limit, settings.student_days


def open_loans(*, student=None, staff=None):
    loans = Loan.objects.filter(outcome=Loan.Outcome.OUT)
    return loans.filter(student=student) if student else loans.filter(staff=staff)


def borrowers(q: str, *, limit: int = 10, account=None) -> list[dict]:
    """Students and staff matching every word, with what they have out (of the campuses in
    force, G4)."""
    words = q.split()[:4]
    if not words:
        return []
    students, staff = (
        Student.objects.filter(status=Student.Status.ACTIVE),
        Staff.objects.filter(status=Staff.Status.ACTIVE),
    )
    if account is not None:
        students = limit_students(account, students)
        staff = limit_staff(account, staff)
    for word in words:
        students = students.filter(
            Q(first_name__icontains=word)
            | Q(middle_name__icontains=word)
            | Q(last_name__icontains=word)
            | Q(admission_number__icontains=word)
        )
        staff = staff.filter(
            Q(first_name__icontains=word)
            | Q(last_name__icontains=word)
            | Q(staff_id__icontains=word)
        )
    from apps.people.services.students import current_classes

    students = list(students.order_by("last_name", "first_name")[:limit])
    staff = list(staff.order_by("last_name", "first_name")[:limit])
    classes = current_classes(s.pk for s in students)
    today = timezone.localdate()
    out = Loan.objects.filter(outcome=Loan.Outcome.OUT)
    counts = {
        ("student", r["student"]): (r["n"], r["late"])
        for r in out.filter(student__in=students)
        .values("student")
        .annotate(n=Count("pk"), late=Count("pk", filter=Q(due_on__lt=today)))
    }
    counts.update(
        {
            ("staff", r["staff"]): (r["n"], r["late"])
            for r in out.filter(staff__in=staff)
            .values("staff")
            .annotate(n=Count("pk"), late=Count("pk", filter=Q(due_on__lt=today)))
        }
    )
    settings = LibrarySettings.current()
    rows = []
    for kind, people in (("student", students), ("staff", staff)):
        for person in people:
            on_loan, late = counts.get((kind, person.pk), (0, 0))
            school_class = classes.get(person.pk) if kind == "student" else None
            rows.append(
                {
                    "kind": kind,
                    "id": str(person.public_id),
                    "full_name": person.full_name,
                    "detail": (
                        " · ".join(
                            x
                            for x in (person.admission_number, school_class and school_class.name)
                            if x
                        )
                        if kind == "student"
                        else f"Staff · {person.staff_id}"
                    ),
                    "on_loan": on_loan,
                    "overdue": late,
                    "limit": limits(kind, settings)[0],
                }
            )
    return rows


# --- the desk ------------------------------------------------------------------------------------


def lend(
    account,
    *,
    student: Student | None = None,
    staff: Staff | None = None,
    numbers: list[str],
    due_on: date | None = None,
    request=None,
) -> list[Loan]:
    if not desk(account):
        raise denied("The librarian lends books at the desk.")
    if (student is None) == (staff is None):
        raise ApiError(
            "Choose who is borrowing.", code="invalid", extra={"borrower": ["Required."]}
        )
    kind = "staff" if staff else "student"
    person = staff or student
    if person.status != "active":
        raise Conflict(f"{person.full_name} isn’t at the school now.", code="not_active")
    settings = LibrarySettings.current()
    limit, days = limits(kind, settings)
    today = timezone.localdate()
    current = open_loans(student=student, staff=staff)
    if current.filter(due_on__lt=today).exists():
        raise Conflict(
            f"{person.full_name} has an overdue book. Return or renew it first.",
            code="has_overdue",
        )
    numbers = [n.strip() for n in numbers if n.strip()]
    if not numbers:
        raise ApiError(
            "Scan or type the copy numbers.", code="invalid", extra={"numbers": ["Required."]}
        )
    if current.count() + len(numbers) > limit:
        raise Conflict(
            f"{person.full_name} can have {limit} books at a time and has {current.count()}.",
            code="over_limit",
        )
    copies = []
    for number in numbers:
        copy = find_copy(number)
        if copy is None:
            raise ApiError(f"No copy numbered {number}.", code="not_found", status=404)
        if copy.status != Copy.Status.AVAILABLE:
            state = copy.get_status_display().lower()
            raise Conflict(
                f"{copy.accession_number} ({copy.book.title}) is {state}.",
                code="copy_unavailable",
            )
        copies.append(copy)
    due_on = due_on or today + timedelta(days=days)
    if due_on <= today:
        raise ApiError(
            "The due day must be after today.", code="invalid", extra={"due_on": ["After today."]}
        )
    made = []
    with atomic():
        for copy in copies:
            copy.status = Copy.Status.ON_LOAN
            copy.save(update_fields=["status", "updated_at"])
            loan = Loan.objects.create(
                copy=copy,
                student=student,
                staff=staff,
                borrowed_on=today,
                due_on=due_on,
                issued_by=account.user,
            )
            made.append(loan)
            record_event(
                "library.lent",
                actor=account.user,
                target=loan,
                summary=f"{copy.accession_number} {copy.book.title} → {person.full_name}",
                request=request,
            )
    return made


def give_back(
    account,
    loan: Loan,
    *,
    damaged: bool = False,
    note: str = "",
    charge=None,
    school=None,
    request=None,
) -> Loan:
    if not desk(account):
        raise denied("The librarian takes returns at the desk.")
    if loan.outcome != Loan.Outcome.OUT:
        raise Conflict("This book is already back.", code="already_returned")
    with atomic():
        loan.outcome = Loan.Outcome.RETURNED_DAMAGED if damaged else Loan.Outcome.RETURNED
        loan.returned_on = timezone.localdate()
        loan.returned_to = account.user
        loan.note = note.strip()[:300]
        loan.save()
        copy = loan.copy
        copy.status = Copy.Status.DAMAGED if damaged else Copy.Status.AVAILABLE
        if damaged and note.strip():
            copy.condition = note.strip()[:200]
        copy.save(update_fields=["status", "condition", "updated_at"])
        if damaged and charge:
            _charge(school, loan, Decimal(charge), f"Library: damaged book {copy.accession_number}")
        record_event(
            "library.returned",
            actor=account.user,
            target=loan,
            summary=f"{copy.accession_number} {copy.book.title}"
            + (" · damaged" if damaged else ""),
            request=request,
        )
    return loan


def lost(account, loan: Loan, *, note: str = "", charge=None, school=None, request=None) -> Loan:
    if not desk(account):
        raise denied("The librarian records lost books.")
    if loan.outcome != Loan.Outcome.OUT:
        raise Conflict("This book is already back.", code="already_returned")
    with atomic():
        loan.outcome = Loan.Outcome.LOST
        loan.returned_on = timezone.localdate()
        loan.returned_to = account.user
        loan.note = note.strip()[:300]
        loan.save()
        copy = loan.copy
        copy.status = Copy.Status.LOST
        copy.save(update_fields=["status", "updated_at"])
        if charge:
            _charge(school, loan, Decimal(charge), f"Library: lost book {copy.accession_number}")
        record_event(
            "library.lost",
            actor=account.user,
            target=loan,
            summary=f"{copy.accession_number} {copy.book.title}",
            request=request,
        )
    return loan


def _charge(school, loan: Loan, amount: Decimal, description: str) -> None:
    """Add the charge to the student's latest unpaid-or-open invoice when Fees is on;
    otherwise (or for staff) it's noted on the loan for the office to collect."""
    if amount <= 0:
        raise ApiError("A charge is above zero.", code="invalid", extra={"charge": ["Above zero."]})
    loan.charge = amount
    loan.save(update_fields=["charge", "updated_at"])
    if loan.student_id is None or school is None or "fees" not in school.enabled_modules:
        return
    from apps.fees.models import Invoice, InvoiceLine
    from apps.fees.services.invoices import recompute

    invoice = (
        Invoice.objects.filter(student=loan.student, state=Invoice.State.ISSUED)
        .order_by("-term__starts_on", "-created_at")
        .first()
    )
    if invoice is None:
        return
    InvoiceLine.objects.create(
        invoice=invoice,
        description=f"{description} · {loan.copy.book.title}"[:120],
        amount=amount,
        kind="adjustment",
    )
    recompute(invoice)
    loan.charged_on_invoice = invoice.number
    loan.save(update_fields=["charged_on_invoice", "updated_at"])


def renew(account, loan: Loan, *, due_on: date | None = None, request=None) -> Loan:
    if not desk(account):
        raise denied("The librarian renews loans.")
    if loan.outcome != Loan.Outcome.OUT:
        raise Conflict("This book is already back.", code="already_returned")
    settings = LibrarySettings.current()
    days = limits("staff" if loan.staff_id else "student", settings)[1]
    today = timezone.localdate()
    due_on = due_on or max(today, loan.due_on) + timedelta(days=days)
    if due_on <= today:
        raise ApiError(
            "The new due day must be after today.",
            code="invalid",
            extra={"due_on": ["After today."]},
        )
    with atomic():
        loan.due_on = due_on
        loan.renewals += 1
        loan.reminded_on = None
        loan.save()
        record_event(
            "library.renewed",
            actor=account.user,
            target=loan,
            summary=f"{loan.copy.accession_number} · due {short(due_on)}",
            request=request,
        )
    return loan


# --- who sees which loans -------------------------------------------------------------------


def visible_loans(account):
    loans = Loan.objects.select_related("copy__book", "student", "staff", "issued_by")
    scope = account.role.data_scope
    if desk(account) or (
        (scope == "all" or account.role.is_system)
        and "view" in account.permission_map().get("library", [])
    ):
        return limit_people(account, loans)  # Multi-Campus (G4): their campuses' borrowers
    if scope in {"own_children", "self"}:
        return loans.filter(student__in=students_for(account))
    return loans.filter(staff__account=account)


# --- reminders -------------------------------------------------------------------------------


def remind_overdue(school, today: date | None = None) -> int:
    """Once the day after the due day, then once a week: the student's family (and the
    student's own account), or the member of staff."""
    from apps.communication.services import notify as notifier
    from apps.notifications.events import LIBRARY_OVERDUE

    if not LibrarySettings.current().reminders:
        return 0
    today = today or timezone.localdate()
    due = (
        Loan.objects.select_related("copy__book", "student__account", "staff__account")
        .filter(outcome=Loan.Outcome.OUT, due_on__lt=today)
        .filter(Q(reminded_on__isnull=True) | Q(reminded_on__lte=today - timedelta(days=7)))
    )
    told = 0
    for loan in due:
        book = loan.copy.book.title
        title = f"Library book overdue · {book}"
        body = f"Due back {short(loan.due_on)} ({loan.copy.accession_number})."
        dedupe = f"library-overdue:{loan.public_id}:{today.isoformat()}"
        if loan.student_id:
            student = loan.student
            notifier.tell_family(
                school,
                LIBRARY_OVERDUE,
                student,
                title=f"{student.first_name}’s library book is overdue · {book}",
                body=body,
                link="/library",
                dedupe=dedupe,
                purpose="library.overdue",
            )
            if student.account_id:
                notifier.notify(
                    school,
                    LIBRARY_OVERDUE,
                    accounts=[student.account],
                    title=title,
                    body=body,
                    link="/library",
                    dedupe=dedupe,
                )
        elif loan.staff and loan.staff.account_id:
            notifier.notify(
                school,
                LIBRARY_OVERDUE,
                accounts=[loan.staff.account],
                title=title,
                body=body,
                link="/library",
                dedupe=dedupe,
            )
        Loan.objects.filter(pk=loan.pk).update(reminded_on=today)
        told += 1
    return told


def summary(account=None) -> dict:
    """The catalogue is the school's; the loans are the campuses in force (G4)."""
    today = timezone.localdate()
    copies = Copy.objects.exclude(status=Copy.Status.WITHDRAWN)
    out = Loan.objects.filter(outcome=Loan.Outcome.OUT)
    if account is not None:
        out = limit_people(account, out)
    return {
        "titles": Book.objects.count(),
        "copies": copies.count(),
        "available": copies.filter(status=Copy.Status.AVAILABLE).count(),
        "on_loan": out.count(),
        "overdue": out.filter(due_on__lt=today).count(),
        "lost": copies.filter(status=Copy.Status.LOST).count(),
    }
