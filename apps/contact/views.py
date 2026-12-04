from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.core.antispam import looks_like_bot

from .serializers import ContactMessageSerializer, ContactReceiptSerializer
from .services import create_contact_message, decoy_reference


class ContactMessageCreateView(APIView):
    """The website's Contact page form."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "contact"

    @extend_schema(
        operation_id="create_contact_message",
        summary="Send a message from the Contact page",
        request=ContactMessageSerializer,
        responses={
            201: ContactReceiptSerializer,
            400: OpenApiResponse(description="Validation errors by field."),
            429: OpenApiResponse(description="Too many messages from this address."),
        },
        tags=["Public website"],
    )
    def post(self, request):
        if looks_like_bot(request.data.get("meta") if isinstance(request.data, dict) else None):
            return Response({"reference": decoy_reference()}, status=status.HTTP_201_CREATED)

        serializer = ContactMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        message = create_contact_message(serializer.validated_data, request=request)
        return Response({"reference": message.reference}, status=status.HTTP_201_CREATED)
