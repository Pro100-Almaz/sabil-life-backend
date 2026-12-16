from rest_framework import serializers

from apps.moderation.models import ReportReason, ReportTargetType, UserBlock

REPORTABLE_TYPES = [c for c in ReportTargetType.choices if c[0] != ReportTargetType.USER]
BLOCK_CONTEXT_TYPES = [
    *REPORTABLE_TYPES,
    ("review", "Review"),
    ("tutor_review", "Tutor review"),
]


class ContentReportCreateSerializer(serializers.Serializer):
    target_type = serializers.ChoiceField(choices=REPORTABLE_TYPES)
    target_id = serializers.CharField(
        max_length=36,
        help_text="UUID for listings and events, integer id for tutor profiles.",
    )
    reason = serializers.ChoiceField(choices=ReportReason.choices)


class ContentReportResponseSerializer(serializers.Serializer):
    detail = serializers.CharField(read_only=True)


class UserBlockCreateSerializer(serializers.Serializer):
    user_id = serializers.UUIDField(
        help_text="owner_id of a listing, user_id of a tutor or author_id of a review."
    )
    target_type = serializers.ChoiceField(
        choices=BLOCK_CONTEXT_TYPES,
        required=False,
        help_text="With target_id: the content the user was blocked from.",
    )
    target_id = serializers.CharField(max_length=36, required=False)


class UserBlockSerializer(serializers.ModelSerializer):
    user_id = serializers.UUIDField(source="blocked.uuid", read_only=True)
    name = serializers.SerializerMethodField()

    class Meta:
        model = UserBlock
        fields = ["user_id", "name", "created_at"]

    def get_name(self, obj: UserBlock) -> str:
        return obj.blocked.full_name.strip() or "Anonymous"
