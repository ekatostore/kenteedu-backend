"""GET /api/v1/dashboard/: the signed-in person's dashboard (screens 04/01–05)."""

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access.authentication import SchoolViewMixin

from . import services


class DashboardView(SchoolViewMixin, APIView):
    """Admin (whole-school staff), teacher (other staff), parent or student. Widgets the role
    may not see, or whose module is off, are left out."""

    @extend_schema(
        tags=["School · dashboard"],
        summary="My dashboard",
        parameters=[OpenApiParameter("child", description="Parents: which child (default: first)")],
    )
    def get(self, request):
        return Response(
            services.for_account(
                self.account, self.school, child_id=request.query_params.get("child")
            )
        )
