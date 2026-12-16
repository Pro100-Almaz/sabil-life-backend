from rest_framework import serializers

from apps.moderation.models import ReportReason, ReportTargetType


class ContentReportCreateSerializer(serializers.Serializer):
    target_type = serializers.ChoiceField(choices=ReportTargetType.choices)
    target_id = serializers.CharField(
        max_length=36,
        help_text="UUID for listings and events, integer id for tutor profiles.",
    )
    reason = serializers.ChoiceField(choices=ReportReason.choices)


class ContentReportResponseSerializer(serializers.Serializer):
    detail = serializers.CharField(read_only=True)
