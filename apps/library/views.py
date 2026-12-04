"""Library API (school addresses; the optional Library module)."""

from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.audit.services import record_event
from apps.core.errors import ApiError, NotFoundError
from apps.core.pagination import PagePagination
from apps.people.services.students import current_classes

from . import serializers as s
from . import services
from .models import Book, Copy, LibrarySettings, Loan

TAG = ["Library"]
VIEW, CREATE, EDIT, DELETE = (
    ("library", "view"),
    ("library", "create"),
    ("library", "edit"),
    ("library", "delete"),
)


def _query(serializer_class, data, *, partial=False):
    found = serializer_class(data=data, partial=partial)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _book(book_id) -> Book:
    found = Book.objects.select_related("subject").filter(public_id=book_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that book.")
    return found


def _loan(view, loan_id) -> Loan:
    found = services.visible_loans(view.account).filter(public_id=loan_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that loan.")
    return found


def _loans(loans) -> list[dict]:
    loans = list(loans)
    classes = current_classes(loan.student_id for loan in loans if loan.student_id)
    today = timezone.localdate()
    return [s.loan_data(loan, today=today, classes=classes) for loan in loans]


def _settings_data(settings: LibrarySettings) -> dict:
    return {
        "student_limit": settings.student_limit,
        "student_days": settings.student_days,
        "staff_limit": settings.staff_limit,
        "staff_days": settings.staff_days,
        "reminders": settings.reminders,
        "prefix": settings.prefix,
        "next_number": f"{settings.prefix}{settings.next_number:05d}",
    }


class OverviewView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Library figures and what you may do")
    def get(self, request):
        return Response(
            {
                "desk": services.desk(self.account),
                "summary": services.summary(self.account),
                "categories": sorted(
                    {c for c in Book.objects.values_list("category", flat=True) if c}
                ),
                "settings": _settings_data(LibrarySettings.current()),
            }
        )


class BookListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(
        tags=TAG,
        summary="The catalogue",
        parameters=[
            OpenApiParameter("q", description="Title, author, ISBN or copy number"),
            OpenApiParameter("category"),
            OpenApiParameter("subject"),
            OpenApiParameter("available", description="1: only titles with a copy in"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        books = Book.objects.select_related("subject")
        if params.get("q"):
            for word in params["q"].split()[:5]:
                books = books.filter(
                    Q(title__icontains=word)
                    | Q(authors__icontains=word)
                    | Q(isbn__icontains=word)
                    | Q(copies__accession_number__iexact=word)
                )
            books = books.distinct()
        if params.get("category"):
            books = books.filter(category=params["category"])
        if params.get("subject"):
            books = books.filter(subject__public_id=params["subject"])
        if params.get("available") == "1":
            books = books.filter(copies__status=Copy.Status.AVAILABLE).distinct()
        paginator = PagePagination()
        page = paginator.paginate_queryset(books.order_by("title"), request, view=self)
        counts = services.availability(page)
        return paginator.get_paginated_response([s.book_data(b, counts) for b in page])

    @extend_schema(tags=TAG, summary="Add a book (and its copies)", request=s.BookSerializer)
    def post(self, request):
        values = _query(s.BookSerializer, request.data)
        book = services.save_book(values, account=self.account, request=request._request)
        return Response(
            s.book_data(book, services.availability([book]), full=True),
            status=status.HTTP_201_CREATED,
        )


class BookDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PATCH": EDIT, "DELETE": DELETE}

    @extend_schema(tags=TAG, summary="A book, its copies and who has them")
    def get(self, request, book_id):
        book = _book(book_id)
        data = s.book_data(book, services.availability([book]), full=services.desk(self.account))
        if services.desk(self.account):
            loans = Loan.objects.select_related("copy__book", "student", "staff").filter(
                copy__book=book
            )
            data["out"] = _loans(loans.filter(outcome=Loan.Outcome.OUT))
            data["history"] = _loans(loans.exclude(outcome=Loan.Outcome.OUT)[:20])
        return Response(data)

    @extend_schema(tags=TAG, summary="Change a book", request=s.BookSerializer)
    def patch(self, request, book_id):
        book = _book(book_id)
        values = _query(s.BookSerializer, request.data, partial=True)
        values.pop("copies", None)
        values.pop("numbers", None)
        services.save_book(values, book=book, account=self.account, request=request._request)
        return Response(s.book_data(book, services.availability([book]), full=True))

    @extend_schema(tags=TAG, summary="Delete a book that was never lent")
    def delete(self, request, book_id):
        services.delete_book(_book(book_id), account=self.account, request=request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CopiesView(SchoolViewMixin, APIView):
    permission_required = CREATE

    @extend_schema(tags=TAG, summary="Add copies", request=s.AddCopiesSerializer)
    def post(self, request, book_id):
        book = _book(book_id)
        if not services.desk(self.account):
            raise services.denied("The librarian keeps the catalogue.")
        values = _query(s.AddCopiesSerializer, request.data)
        made = services.add_copies(
            book,
            count=values.get("copies", 0),
            numbers=values.get("numbers"),
            acquired_on=values.get("acquired_on"),
            account=self.account,
        )
        return Response({"added": [s.copy_data(c) for c in made]}, status=status.HTTP_201_CREATED)


class CopyView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(tags=TAG, summary="Find a copy by its number (the desk's scanner)")
    def get(self, request):
        number = request.query_params.get("number", "")
        copy = services.find_copy(number) if number.strip() else None
        if copy is None:
            raise NotFoundError(f"No copy numbered {number.strip()}.")
        loan = (
            Loan.objects.select_related("copy__book", "student", "staff")
            .filter(copy=copy, outcome=Loan.Outcome.OUT)
            .first()
        )
        return Response(
            {
                **s.copy_data(copy),
                "book": {"id": str(copy.book.public_id), "title": copy.book.title},
                "loan": _loans([loan])[0] if loan else None,
            }
        )


class CopyDetailView(SchoolViewMixin, APIView):
    permission_required = EDIT

    def _copy(self, copy_id) -> Copy:
        found = Copy.objects.select_related("book").filter(public_id=copy_id).first()
        if found is None:
            raise NotFoundError("We couldn’t find that copy.")
        return found

    @extend_schema(tags=TAG, summary="Change a copy's state", request=s.CopySerializer)
    def patch(self, request, copy_id):
        values = _query(s.CopySerializer, request.data)
        copy = services.change_copy(
            self._copy(copy_id), values, account=self.account, request=request._request
        )
        return Response(s.copy_data(copy))


class BorrowersView(SchoolViewMixin, APIView):
    permission_required = CREATE

    @extend_schema(
        tags=TAG, summary="Find a borrower", parameters=[OpenApiParameter("q", required=True)]
    )
    def get(self, request):
        q = request.query_params.get("q", "").strip()
        return Response(
            {"results": services.borrowers(q, account=self.account) if len(q) >= 2 else []}
        )


class LoanListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(
        tags=TAG,
        summary="Loans",
        parameters=[
            OpenApiParameter("show", enum=["out", "overdue", "back", "all"]),
            OpenApiParameter("student"),
            OpenApiParameter("staff"),
            OpenApiParameter("q"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        loans = services.visible_loans(self.account)
        today = timezone.localdate()
        show = params.get("show", "out")
        if show == "out":
            loans = loans.filter(outcome=Loan.Outcome.OUT)
        elif show == "overdue":
            loans = loans.filter(outcome=Loan.Outcome.OUT, due_on__lt=today)
        elif show == "back":
            loans = loans.exclude(outcome=Loan.Outcome.OUT)
        if params.get("student"):
            loans = loans.filter(student__public_id=params["student"])
        if params.get("staff"):
            loans = loans.filter(staff__public_id=params["staff"])
        if params.get("q"):
            for word in params["q"].split()[:4]:
                loans = loans.filter(
                    Q(copy__book__title__icontains=word)
                    | Q(copy__accession_number__iexact=word)
                    | Q(student__first_name__icontains=word)
                    | Q(student__last_name__icontains=word)
                    | Q(student__admission_number__icontains=word)
                    | Q(staff__first_name__icontains=word)
                    | Q(staff__last_name__icontains=word)
                )
        order = ["due_on"] if show in {"out", "overdue"} else ["-returned_on", "-borrowed_on"]
        paginator = PagePagination()
        page = paginator.paginate_queryset(loans.order_by(*order), request, view=self)
        return paginator.get_paginated_response(_loans(page))

    @extend_schema(tags=TAG, summary="Lend copies", request=s.LendSerializer)
    def post(self, request):
        values = _query(s.LendSerializer, request.data)
        made = services.lend(
            self.account,
            student=values.get("student"),
            staff=values.get("staff"),
            numbers=values["numbers"],
            due_on=values.get("due_on"),
            request=request._request,
        )
        return Response({"results": _loans(made)}, status=status.HTTP_201_CREATED)


class ReturnView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(tags=TAG, summary="Take a book back", request=s.ReturnSerializer)
    def post(self, request, loan_id):
        values = _query(s.ReturnSerializer, request.data)
        loan = services.give_back(
            self.account,
            _loan(self, loan_id),
            damaged=values["damaged"],
            note=values["note"],
            charge=values.get("charge"),
            school=self.school,
            request=request._request,
        )
        return Response(_loans([loan])[0])


class ReturnByNumberView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(
        tags=TAG, summary="Take a book back by its number", request=s.ReturnByNumberSerializer
    )
    def post(self, request):
        values = _query(s.ReturnByNumberSerializer, request.data)
        copy = services.find_copy(values["number"])
        loan = (
            Loan.objects.select_related("copy__book", "student", "staff")
            .filter(copy=copy, outcome=Loan.Outcome.OUT)
            .first()
            if copy
            else None
        )
        if copy is None:
            raise NotFoundError(f"No copy numbered {values['number'].strip()}.")
        if loan is None:
            raise ApiError(
                f"{copy.accession_number} ({copy.book.title}) isn’t on loan.",
                code="not_on_loan",
                status=409,
            )
        loan = services.give_back(
            self.account,
            loan,
            damaged=values["damaged"],
            note=values["note"],
            charge=values.get("charge"),
            school=self.school,
            request=request._request,
        )
        return Response(_loans([loan])[0])


class RenewView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(tags=TAG, summary="Renew", request=s.RenewSerializer)
    def post(self, request, loan_id):
        values = _query(s.RenewSerializer, request.data)
        loan = services.renew(
            self.account,
            _loan(self, loan_id),
            due_on=values.get("due_on"),
            request=request._request,
        )
        return Response(_loans([loan])[0])


class LostView(SchoolViewMixin, APIView):
    permission_required = EDIT

    @extend_schema(tags=TAG, summary="Record a lost book", request=s.ReturnSerializer)
    def post(self, request, loan_id):
        values = _query(s.ReturnSerializer, request.data)
        loan = services.lost(
            self.account,
            _loan(self, loan_id),
            note=values["note"],
            charge=values.get("charge"),
            school=self.school,
            request=request._request,
        )
        return Response(_loans([loan])[0])


class SettingsView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PUT": EDIT}

    @extend_schema(tags=TAG, summary="Loan limits and reminders")
    def get(self, request):
        return Response(_settings_data(LibrarySettings.current()))

    @extend_schema(tags=TAG, summary="Change loan limits", request=s.SettingsSerializer)
    def put(self, request):
        if not services.desk(self.account):
            raise services.denied("The librarian sets the loan limits.")
        values = _query(s.SettingsSerializer, request.data)
        settings = LibrarySettings.current()
        for key, value in values.items():
            setattr(settings, key, value)
        settings.save()
        record_event(
            "library.settings_saved",
            actor=request.user,
            target=settings,
            summary=(
                f"Students {settings.student_limit} for {settings.student_days} days, staff "
                f"{settings.staff_limit} for {settings.staff_days} days"
            ),
            request=request._request,
        )
        return Response(_settings_data(settings))
