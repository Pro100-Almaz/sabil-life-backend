"""drf-spectacular schema hints for the moderation endpoints."""

from drf_spectacular.utils import OpenApiResponse

from apps.core.schema import UNAUTHORIZED_EXAMPLES, ErrorResponseSerializer
from apps.moderation.serializers import (
    ContentReportCreateSerializer,
    ContentReportResponseSerializer,
    UserBlockCreateSerializer,
    UserBlockSerializer,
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

BLOCK_LIST_SCHEMA = {
    "summary": "List blocked users",
    "description": "Users the caller has blocked, most recent first.",
}

BLOCK_CREATE_SCHEMA = {
    "summary": "Block a user",
    "description": (
        "Hides everything the user publishes (listings, events, tutor profile, "
        "reviews) from the caller, unfollows them and alerts the moderators. "
        "Blocking someone twice returns 200."
    ),
    "request": UserBlockCreateSerializer,
    "responses": {
        201: OpenApiResponse(UserBlockSerializer, "User blocked."),
        200: OpenApiResponse(UserBlockSerializer, "User was already blocked."),
        400: OpenApiResponse(description="Field errors, e.g. blocking yourself."),
        404: OpenApiResponse(ErrorResponseSerializer, "No such user."),
    },
}

BLOCK_DELETE_SCHEMA = {
    "summary": "Unblock a user",
    "description": "Their content becomes visible again. Follows are not restored.",
    "responses": {204: OpenApiResponse(description="User is not blocked.")},
}
