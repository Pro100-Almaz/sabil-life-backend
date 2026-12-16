"""
Moderation views.

  POST   /api/v1/reports/          — report a listing, event or tutor profile.
  GET    /api/v1/blocks/           — users the caller has blocked.
  POST   /api/v1/blocks/           — block a user.
  DELETE /api/v1/blocks/{user_id}/ — unblock a user.
"""

import logging

from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import generics, permissions, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.moderation.models import UserBlock
from apps.moderation.schema import (
    BLOCK_CREATE_SCHEMA,
    BLOCK_DELETE_SCHEMA,
    BLOCK_LIST_SCHEMA,
    CONTENT_REPORT_CREATE_SCHEMA,
)
from apps.moderation.serializers import (
    ContentReportCreateSerializer,
    UserBlockCreateSerializer,
    UserBlockSerializer,
)
from apps.moderation.services import (
    admin_path,
    block_user,
    get_public_target,
    notify_staff_of_content_report,
    reports_path,
    submit_report,
)
from apps.users.models import CustomUser

logger = logging.getLogger(__name__)


def _alert_staff(request, report, target) -> None:
    notify_staff_of_content_report(
        report,
        reports_url=request.build_absolute_uri(reports_path(report)),
        item_url=request.build_absolute_uri(admin_path(target)),
    )


class ContentReportView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "report"

    @extend_schema(**CONTENT_REPORT_CREATE_SCHEMA)
    @transaction.atomic  # the report and its alert are saved together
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
            _alert_staff(request, report, target)
            logger.info("User %s filed content report %s.", request.user.pk, report.pk)
        return Response(
            {"detail": "Content reported."},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class UserBlockListCreateView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = UserBlockSerializer
    filter_backends = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "block"

    def get_throttles(self):
        return super().get_throttles() if self.request.method == "POST" else []

    def get_queryset(self):
        return UserBlock.objects.filter(blocker=self.request.user).select_related(
            "blocked"
        )

    @extend_schema(**BLOCK_LIST_SCHEMA)
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(**BLOCK_CREATE_SCHEMA)
    @transaction.atomic  # the block, its report and the alert are saved together
    def post(self, request, version=None):
        serializer = UserBlockCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if data["user_id"] == request.user.uuid:
            raise ValidationError({"user_id": ["You cannot block yourself."]})
        blocked = get_object_or_404(CustomUser, uuid=data["user_id"])
        already_blocked = self.get_queryset().filter(blocked=blocked).exists()
        block, report = block_user(
            blocker=request.user,
            blocked=blocked,
            target_type=data.get("target_type", ""),
            target_id=data.get("target_id", ""),
        )
        if report is not None:
            _alert_staff(request, report, blocked)
        return Response(
            UserBlockSerializer(block).data,
            status=status.HTTP_200_OK if already_blocked else status.HTTP_201_CREATED,
        )


class UserBlockDeleteView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(**BLOCK_DELETE_SCHEMA)
    def delete(self, request, user_id, version=None):
        # Idempotent: unblocking someone who isn't blocked is fine.
        UserBlock.objects.filter(blocker=request.user, blocked__uuid=user_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
