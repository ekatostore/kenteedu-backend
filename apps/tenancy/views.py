"""Public school lookup for step 1 of the website's sign-in (src/features/auth/api.ts)."""

from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.errors import ApiError

from . import statuses
from .models import School

MAX_RESULTS = 8


def _public(school: School) -> dict:
    return {"slug": school.slug, "name": school.name, "town": school.city, "region": school.region}


class SchoolLookupView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "school_lookup"

    @extend_schema(
        tags=["Public website"],
        summary="Find a school to sign in to (by address or by name/town)",
        parameters=[OpenApiParameter("slug"), OpenApiParameter("q")],
    )
    def get(self, request):
        listed = School.objects.filter(status__in=statuses.SERVABLE)
        slug = (request.query_params.get("slug") or "").strip().lower()
        query = (request.query_params.get("q") or "").strip()
        if slug:
            schools = listed.filter(slug=slug)[:1]
        elif len(query) >= 2:
            words = [word for word in query.split() if word][:5]
            condition = Q()
            for word in words:
                condition &= (
                    Q(name__icontains=word) | Q(city__icontains=word) | Q(slug__icontains=word)
                )
            schools = listed.filter(condition).order_by("name")[:MAX_RESULTS]
        else:
            raise ApiError(
                "Give a school address (slug) or at least 2 characters to search (q).",
                code="invalid_query",
            )
        return Response({"results": [_public(school) for school in schools]})
