"""GET /api/v1/live/ticket/: a ticket (and the address) for the live connection."""

from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin

from . import tickets


class TicketView(SchoolViewMixin, APIView):
    permission_required = None  # anyone signed in

    @extend_schema(tags=["Live"], summary="A one-minute ticket for the live connection")
    def get(self, request):
        ticket = tickets.issue(self.school, self.account)
        # url is null when live updates are off: the app keeps polling.
        return Response({"url": tickets.url(ticket)})
