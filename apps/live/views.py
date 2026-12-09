from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin

from . import tickets


class TicketView(SchoolViewMixin, APIView):
    permission_required = None

    @extend_schema(tags=["Live"], summary="A one-minute ticket for the live connection")
    def get(self, request):
        ticket = tickets.issue(self.school, self.account)
        return Response({"url": tickets.url(ticket)})
