"""
Moderation views.

  POST /api/v1/reports/ — report a listing, event or tutor profile.
"""

import logging

from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.moderation.schema import CONTENT_REPORT_CREATE_SCHEMA
from apps.moderation.serializers import ContentReportCreateSerializer
from apps.moderation.services import (
    admin_path,
    get_public_target,
    notify_staff_of_content_report,
    reports_path,
    submit_report,
)

logger = logging.getLogger(__name__)


class ContentReportView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(**CONTENT_REPORT_CREATE_SCHEMA)
    def post(self, request, version=None):
        serializer = ContentReportCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        target = get_public_target(data["target_type"], data["target_id"])
        if target is None:
            raise NotFound("The reported content was not found.")

        report, created, needs_alert = submit_report(
            reporter=request.user,
            target_type=data["target_type"],
            target=target,
            reason=data["reason"],
        )
        if needs_alert:
            notify_staff_of_content_report(
                report,
                reports_url=request.build_absolute_uri(reports_path(report)),
                item_url=request.build_absolute_uri(admin_path(target)),
            )
            logger.info("User %s filed content report %s.", request.user.pk, report.pk)
        return Response(
            {"detail": "Content reported."},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )
