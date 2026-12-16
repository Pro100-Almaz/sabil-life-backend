"""drf-spectacular schema hints for the moderation endpoints."""

from drf_spectacular.utils import OpenApiResponse

from apps.core.schema import UNAUTHORIZED_EXAMPLES, ErrorResponseSerializer
from apps.moderation.serializers import (
    ContentReportCreateSerializer,
    ContentReportResponseSerializer,
)

CONTENT_REPORT_CREATE_SCHEMA = {
    "summary": "Report a listing, event or tutor profile",
    "description": (
        "Any authenticated user can report publicly visible provider content. "
        "One report per user and item: a repeat updates the reason and returns 200. "
        "Reviews use their own /reviews/{id}/report/ and /tutor-reviews/{id}/report/."
    ),
    "request": ContentReportCreateSerializer,
    "responses": {
        201: OpenApiResponse(ContentReportResponseSerializer, "Report created."),
        200: OpenApiResponse(ContentReportResponseSerializer, "Report updated."),
        400: OpenApiResponse(description="Field errors, e.g. an unknown reason."),
        401: OpenApiResponse(
            ErrorResponseSerializer, "Unauthorized", examples=UNAUTHORIZED_EXAMPLES
        ),
        404: OpenApiResponse(
            ErrorResponseSerializer, "The item does not exist or is not public."
        ),
    },
}
