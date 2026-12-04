"""Hostel API (school addresses; the optional Hostel module)."""

from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin
from apps.campuses.services import limit_students
from apps.core.errors import ApiError, NotFoundError
from apps.core.pagination import PagePagination
from apps.people.services.scope import students_for
from apps.people.services.students import current_classes

from . import serializers as s
from . import services
from .models import Boarder, Exeat, Hostel

TAG = ["Hostel"]
VIEW, CREATE, EDIT, DELETE = (
    ("hostel", "view"),
    ("hostel", "create"),
    ("hostel", "edit"),
    ("hostel", "delete"),
)


def _query(serializer_class, data, *, partial=False):
    found = serializer_class(data=data, partial=partial)
    found.is_valid(raise_exception=True)
    return found.validated_data


def _hostel(view, hostel_id) -> Hostel:
    found = services.visible_hostels(view.account).filter(public_id=hostel_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that hostel.")
    return found


def _boarders(rows) -> list[dict]:
    rows = list(rows)
    classes = current_classes(r.student_id for r in rows)
    return [s.boarder_data(r, classes=classes) for r in rows]


def _exeats(rows) -> list[dict]:
    rows = list(rows)
    classes = current_classes(r.student_id for r in rows)
    return [s.exeat_data(r, classes=classes) for r in rows]


def _search(rows, q: str):
    for word in (q or "").split()[:4]:
        rows = rows.filter(
            Q(student__first_name__icontains=word)
            | Q(student__middle_name__icontains=word)
            | Q(student__last_name__icontains=word)
            | Q(student__admission_number__icontains=word)
        )
    return rows


class OverviewView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Hostels and what you may do")
    def get(self, request):
        manages = services.manages(self.account)
        hostels = list(services.visible_hostels(self.account).order_by("name"))
        counts = services.boarder_counts(hostels)
        beds = services.beds_in(hostels)
        mine = set(services.staff_hostels(self.account).values_list("pk", flat=True))
        return Response(
            {
                "manages": manages,
                "summary": services.summary(self.account) if manages else None,
                "hostels": [
                    {
                        **s.hostel_data(h, boarders=counts.get(h.pk, 0), beds=beds.get(h.pk, 0)),
                        "on_staff": h.pk in mine,
                    }
                    for h in hostels
                ],
                "staff": [s.person(p) for p in services.house_staff()] if manages else [],
            }
        )


class HostelListView(SchoolViewMixin, APIView):
    permission_required = CREATE

    @extend_schema(tags=TAG, summary="Add a hostel", request=s.HostelSerializer)
    def post(self, request):
        values = _query(s.HostelSerializer, request.data)
        hostel = services.save_hostel(values, account=self.account, request=request._request)
        return Response(_detail(self, hostel), status=status.HTTP_201_CREATED)


def _detail(view, hostel: Hostel) -> dict:
    rooms = list(hostel.rooms.all())
    taken = services.beds_taken(rooms)
    boarders = services.open_boarders().filter(hostel=hostel).select_related("student", "room")
    if view.account.role.data_scope in {"own_children", "self"}:
        boarders = boarders.filter(student__in=students_for(view.account))
    elif not services.on_staff(view.account, hostel):
        # Multi-Campus (G4): the office sees its campuses' boarders; house staff their house.
        boarders = limit_students(view.account, boarders, "student")
    boarders = boarders.order_by("room__position", "room__name", "bed", "student__last_name")
    rows = _boarders(boarders)
    return {
        **s.hostel_data(hostel, boarders=len(rows), beds=sum(r.beds for r in rooms), detail=True),
        "rooms": [s.room_data(r, taken=taken.get(r.pk, 0)) for r in rooms],
        "boarder_list": rows,
        "runs": services.runs(view.account, hostel),
    }


class HostelDetailView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "PATCH": EDIT, "DELETE": DELETE}

    @extend_schema(tags=TAG, summary="A hostel: rooms, staff and boarders")
    def get(self, request, hostel_id):
        return Response(_detail(self, _hostel(self, hostel_id)))

    @extend_schema(tags=TAG, summary="Change a hostel (and its rooms)", request=s.HostelSerializer)
    def patch(self, request, hostel_id):
        hostel = _hostel(self, hostel_id)
        values = _query(s.HostelSerializer, request.data, partial=True)
        services.save_hostel(values, hostel=hostel, account=self.account, request=request._request)
        hostel.refresh_from_db()
        return Response(_detail(self, hostel))

    @extend_schema(tags=TAG, summary="Delete a hostel without boarders")
    def delete(self, request, hostel_id):
        services.delete_hostel(
            _hostel(self, hostel_id), account=self.account, request=request._request
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class BoarderListView(SchoolViewMixin, APIView):
    permission_required = {"GET": VIEW, "POST": CREATE}

    @extend_schema(
        tags=TAG,
        summary="Boarders",
        parameters=[
            OpenApiParameter("hostel"),
            OpenApiParameter("room"),
            OpenApiParameter("student"),
            OpenApiParameter("q"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        rows = Boarder.objects.select_related("student", "hostel", "room")
        if params.get("student"):
            rows = rows.filter(student__public_id=params["student"])
        else:
            rows = services.open_boarders().select_related("student", "hostel", "room")
        if not services.manages(self.account):
            rows = rows.filter(hostel__in=services.visible_hostels(self.account))
            if self.account.role.data_scope in {"own_children", "self"}:
                rows = rows.filter(student__in=students_for(self.account))
        else:
            rows = limit_students(self.account, rows, "student")  # Multi-Campus (G4)
        if params.get("hostel"):
            rows = rows.filter(hostel__public_id=params["hostel"])
        if params.get("room"):
            rows = rows.filter(room__public_id=params["room"])
        rows = _search(rows, params.get("q", ""))
        paginator = PagePagination()
        page = paginator.paginate_queryset(
            rows.order_by("hostel__name", "room__position", "student__last_name", "-starts_on"),
            request,
            view=self,
        )
        return paginator.get_paginated_response(_boarders(page))

    @extend_schema(tags=TAG, summary="Give a student a bed", request=s.BoarderInputSerializer)
    def post(self, request):
        values = dict(_query(s.BoarderInputSerializer, request.data))
        boarder = services.add_boarder(
            self.account,
            values.pop("student"),
            values.pop("hostel"),
            values,
            request=request._request,
        )
        return Response(_boarders([boarder])[0], status=status.HTTP_201_CREATED)


class BoarderDetailView(SchoolViewMixin, APIView):
    permission_required = EDIT

    def _boarder(self, boarder_id) -> Boarder:
        found = (
            Boarder.objects.select_related("student", "hostel", "room")
            .filter(public_id=boarder_id)
            .first()
        )
        if found is None:
            raise NotFoundError("We couldn’t find that boarder.")
        return found

    @extend_schema(
        tags=TAG,
        summary="Change a boarder's room or bed, or hostel",
        request=s.BoarderUpdateSerializer,
    )
    def patch(self, request, boarder_id):
        values = _query(s.BoarderUpdateSerializer, request.data)
        boarder = services.change_boarder(
            self.account, self._boarder(boarder_id), values, request=request._request
        )
        return Response(_boarders([boarder])[0])

    @extend_schema(
        tags=TAG, summary="End a stay (no longer a boarder)", request=s.EndStaySerializer
    )
    def delete(self, request, boarder_id):
        values = _query(s.EndStaySerializer, request.data or {})
        boarder = services.end_boarding(
            self.account, self._boarder(boarder_id), on=values.get("on"), request=request._request
        )
        return Response(_boarders([boarder])[0])


EXEAT_SHOWS = ("current", "upcoming", "out", "late", "back", "all")


class ExeatListView(SchoolViewMixin, APIView):
    """House staff grant exeats for their hostel's boarders (the service checks that), so
    this needs only the view permission."""

    permission_required = VIEW

    @extend_schema(
        tags=TAG,
        summary="Exeats",
        parameters=[
            OpenApiParameter("show", enum=EXEAT_SHOWS),
            OpenApiParameter("hostel"),
            OpenApiParameter("student"),
            OpenApiParameter("q"),
            OpenApiParameter("page"),
        ],
    )
    def get(self, request):
        params = request.query_params
        rows = services.visible_exeats(self.account)
        now = timezone.now()
        show = params.get("show") or "current"
        live = rows.filter(cancelled_at__isnull=True, returned_at__isnull=True)
        if show == "current":  # waiting to go or out
            rows = live
        elif show == "upcoming":
            rows = live.filter(left_at__isnull=True)
        elif show == "out":
            rows = live.filter(left_at__isnull=False)
        elif show == "late":
            rows = live.filter(left_at__isnull=False, due_back_at__lt=now)
        elif show == "back":
            rows = rows.filter(returned_at__isnull=False)
        if params.get("hostel"):
            rows = rows.filter(hostel__public_id=params["hostel"])
        if params.get("student"):
            rows = rows.filter(student__public_id=params["student"])
        rows = _search(rows, params.get("q", ""))
        order = (
            ("leaves_at",) if show in {"current", "upcoming", "out", "late"} else ("-leaves_at",)
        )
        paginator = PagePagination()
        page = paginator.paginate_queryset(rows.order_by(*order), request, view=self)
        return paginator.get_paginated_response(_exeats(page))

    @extend_schema(tags=TAG, summary="Grant an exeat", request=s.ExeatInputSerializer)
    def post(self, request):
        values = dict(_query(s.ExeatInputSerializer, request.data))
        exeat = services.grant_exeat(
            self.account,
            values.pop("student"),
            values,
            school=self.school,
            request=request._request,
        )
        return Response(_exeats([exeat])[0], status=status.HTTP_201_CREATED)


def _exeat(view, exeat_id) -> Exeat:
    found = services.visible_exeats(view.account).filter(public_id=exeat_id).first()
    if found is None:
        raise NotFoundError("We couldn’t find that exeat.")
    return found


class ExeatDetailView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(
        tags=TAG, summary="Change an exeat (or extend it)", request=s.ExeatUpdateSerializer
    )
    def patch(self, request, exeat_id):
        values = _query(s.ExeatUpdateSerializer, request.data, partial=True)
        exeat = services.change_exeat(
            self.account, _exeat(self, exeat_id), values, request=request._request
        )
        return Response(_exeats([exeat])[0])


class ExeatActionView(SchoolViewMixin, APIView):
    permission_required = VIEW

    @extend_schema(tags=TAG, summary="Mark an exeat: left, back or cancel", request=None)
    def post(self, request, exeat_id, action):
        if action not in {"left", "back", "cancel"}:
            raise ApiError("Unknown action.", code="invalid")
        exeat = services.exeat_action(
            self.account,
            _exeat(self, exeat_id),
            action,
            school=self.school,
            request=request._request,
        )
        return Response(_exeats([exeat])[0])


class RollCallView(SchoolViewMixin, APIView):
    """The nightly roll call: the house staff (or the office) mark each boarder."""

    permission_required = VIEW

    def _data(self, hostel, day):
        found = services.roll_call(self.account, hostel, day)
        sheet = found["roll_call"]
        classes = current_classes(b.student_id for b in found["boarders"])
        return {
            "hostel": s.hostel_data(hostel),
            "date": day,
            "submitted_at": sheet.submitted_at if sheet else None,
            "boarders": [
                {
                    **s.boarder_data(b, classes=classes),
                    "status": found["marks"].get(b.student_id),
                    "on_exeat": b.student_id in found["away"],
                }
                for b in found["boarders"]
            ],
        }

    @extend_schema(tags=TAG, summary="A night's roll call", parameters=[OpenApiParameter("date")])
    def get(self, request, hostel_id):
        values = _query(s.RollQuerySerializer, request.query_params)
        hostel = _hostel(self, hostel_id)
        return Response(self._data(hostel, values.get("date") or timezone.localdate()))

    @extend_schema(
        tags=TAG, summary="Save (or submit) the roll call", request=s.RollInputSerializer
    )
    def put(self, request, hostel_id):
        values = _query(s.RollInputSerializer, request.data)
        hostel = _hostel(self, hostel_id)
        day = values.get("date") or timezone.localdate()
        services.save_roll_call(
            self.account,
            hostel,
            day,
            {m["student"].pk: m["status"] for m in values["marks"]},
            submit=values["submit"],
            school=self.school,
        )
        return Response(self._data(hostel, day))


class FamilyView(SchoolViewMixin, APIView):
    """Parents and students: each child's hostel, room and house staff, and their exeats."""

    permission_required = VIEW

    @extend_schema(tags=TAG, summary="My children's boarding")
    def get(self, request):
        students = students_for(self.account)
        stays = list(
            services.open_boarders()
            .filter(student__in=students)
            .select_related("student", "hostel__master", "room")
        )
        classes = current_classes(b.student_id for b in stays)
        exeats: dict[int, list] = {}
        recent = (
            Exeat.objects.filter(
                student__in=[b.student_id for b in stays], cancelled_at__isnull=True
            )
            .select_related("student", "hostel")
            .order_by("-leaves_at")
        )
        for exeat in recent:
            exeats.setdefault(exeat.student_id, [])
            if len(exeats[exeat.student_id]) < 5:
                exeats[exeat.student_id].append(exeat)
        return Response(
            {
                "results": [
                    {
                        **s.boarder_data(b, classes=classes),
                        "hostel_detail": s.hostel_data(b.hostel, detail=True),
                        "exeats": [
                            s.exeat_data(e, classes=classes) for e in exeats.get(b.student_id, [])
                        ],
                    }
                    for b in stays
                ]
            }
        )
