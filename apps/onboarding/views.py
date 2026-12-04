from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.antispam import looks_like_bot

from .serializers import OnboardingReceiptSerializer, OnboardingRequestSerializer
from .services import CONFIRMATION_CHANNELS, create_onboarding_request, decoy_reference


class OnboardingRequestCreateView(APIView):
    """The website's "Request to join" form."""

    authentication_classes: list = []  # public: no session, so no CSRF token needed
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "onboarding"

    @extend_schema(
        operation_id="create_onboarding_request",
        summary="Send a request to join",
        request=OnboardingRequestSerializer,
        responses={
            201: OnboardingReceiptSerializer,
            200: OpenApiResponse(
                OnboardingReceiptSerializer,
                description="The same request was already sent in the last 24 hours.",
            ),
            400: OpenApiResponse(description="Validation errors, nested like the request."),
            429: OpenApiResponse(description="Too many requests from this address."),
        },
        tags=["Public website"],
    )
    def post(self, request):
        if looks_like_bot(request.data.get("meta") if isinstance(request.data, dict) else None):
            return Response(
                {"reference": decoy_reference(), "confirmation_channels": CONFIRMATION_CHANNELS},
                status=status.HTTP_201_CREATED,
            )

        serializer = OnboardingRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        onboarding_request, created = create_onboarding_request(
            serializer.validated_data, request=request
        )
        return Response(
            {
                "reference": onboarding_request.reference,
                "confirmation_channels": CONFIRMATION_CHANNELS,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )
