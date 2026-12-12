"""
Review serializers — Phase 7.

Three shapes:
  ReviewListSerializer   — public read. Exposes author_id but never author.email.
  ReviewCreateSerializer — family POST. Validates engagement gate + uniqueness.
  ReviewUpdateSerializer — family PATCH. Updates rating/text only.
"""

from django.db import IntegrityError
from rest_framework import serializers

from apps.reviews.models import Review, TutorReview
from apps.reviews.profanity import contains_profanity
from apps.reviews.services import can_review, can_review_tutor


class CleanTextMixin:
    def validate_text(self, value: str) -> str:
        if contains_profanity(value):
            raise serializers.ValidationError(
                "Your review contains language that isn't allowed."
            )
        return value


class ReviewListSerializer(serializers.ModelSerializer):
    """
    Public read serializer — safe to expose without authentication.

    author_name is author.full_name, falling back to "Anonymous" if blank.
    author.email is intentionally excluded.
    """

    author_name = serializers.SerializerMethodField()
    author_id = serializers.UUIDField(source="author.uuid", read_only=True)

    class Meta:
        model = Review
        fields = ["id", "rating", "text", "author_name", "created_at", "author_id"]
        read_only_fields = fields

    def get_author_name(self, obj: Review) -> str:
        name = getattr(obj.author, "full_name", "") or ""
        return name.strip() or "Anonymous"


class ReviewCreateSerializer(CleanTextMixin, serializers.Serializer):
    """
    Input serializer for POST /api/v1/listings/{listing_id}/reviews/.

    Validates:
    1. rating is 1-5.
    2. Engagement gate: family must have evidence of engagement for
       TUTORING / MASTERCLASSES listings (see services.can_review).
    3. Uniqueness: one review per (listing, author). Converts IntegrityError
       to a 409-friendly ValidationError that the view catches.
    """

    rating = serializers.IntegerField(min_value=1, max_value=5)
    text = serializers.CharField(allow_blank=True, default="", required=False)

    def validate(self, attrs):
        request = self.context.get("request")
        listing = self.context.get("listing")

        if request and listing and not can_review(request.user, listing):
            raise serializers.ValidationError(
                {
                    "non_field_errors": [
                        "You haven't engaged with this listing yet. "
                        "For tutoring listings you need an accepted or "
                        "completed inquiry; for masterclass listings you "
                        "need an active or past subscription."
                    ]
                }
            )
        return attrs

    def create(self, validated_data):
        request = self.context["request"]
        listing = self.context["listing"]
        try:
            return Review.objects.create(
                listing=listing,
                author=request.user,
                rating=validated_data["rating"],
                text=validated_data.get("text", ""),
            )
        except IntegrityError as exc:
            raise serializers.ValidationError(
                {"non_field_errors": ["You have already reviewed this listing."]}
            ) from exc


class ReviewUpdateSerializer(CleanTextMixin, serializers.ModelSerializer):
    """
    Input serializer for PATCH /api/v1/reviews/{id}/.

    Only rating and text are updatable. No uniqueness re-check needed.
    """

    class Meta:
        model = Review
        fields = ["rating", "text"]
        extra_kwargs = {
            "rating": {"min_value": 1, "max_value": 5},
            "text": {"allow_blank": True, "required": False},
        }


class TutorReviewListSerializer(serializers.ModelSerializer):
    """
    Public read serializer for tutor reviews — safe to expose without auth.

    author_name is author.full_name, falling back to "Anonymous" if blank.
    author.email is intentionally excluded.
    """

    author_name = serializers.SerializerMethodField()
    author_id = serializers.UUIDField(source="author.uuid", read_only=True)

    class Meta:
        model = TutorReview
        fields = ["id", "rating", "text", "author_name", "created_at", "author_id"]
        read_only_fields = fields

    def get_author_name(self, obj: TutorReview) -> str:
        name = getattr(obj.author, "full_name", "") or ""
        return name.strip() or "Anonymous"


class TutorReviewCreateSerializer(CleanTextMixin, serializers.Serializer):
    """
    Input serializer for POST /api/v1/tutors/{tutor_id}/reviews/.

    Validates:
    1. rating is 1-5.
    2. Engagement gate: family must have a CONTACTED / ACCEPTED / COMPLETED
       inquiry with this tutor (see services.can_review_tutor).
    3. Uniqueness: one review per (tutor, author). Converts IntegrityError
       to a 409-friendly ValidationError that the view catches.
    """

    rating = serializers.IntegerField(min_value=1, max_value=5)
    text = serializers.CharField(allow_blank=True, default="", required=False)

    def validate(self, attrs):
        request = self.context.get("request")
        tutor = self.context.get("tutor")

        if request and tutor and not can_review_tutor(request.user, tutor):
            raise serializers.ValidationError(
                {
                    "non_field_errors": [
                        "You can only review a tutor you have engaged with."
                    ]
                }
            )
        return attrs

    def create(self, validated_data):
        request = self.context["request"]
        tutor = self.context["tutor"]
        try:
            return TutorReview.objects.create(
                tutor=tutor,
                author=request.user,
                rating=validated_data["rating"],
                text=validated_data.get("text", ""),
            )
        except IntegrityError as exc:
            raise serializers.ValidationError(
                {"detail": "You have already reviewed this tutor."}
            ) from exc


class TutorReviewUpdateSerializer(CleanTextMixin, serializers.ModelSerializer):
    """
    Input serializer for PATCH /api/v1/tutor-reviews/{id}/.

    Only rating and text are updatable. No uniqueness re-check needed.
    """

    class Meta:
        model = TutorReview
        fields = ["rating", "text"]
        extra_kwargs = {
            "rating": {"min_value": 1, "max_value": 5},
            "text": {"allow_blank": True, "required": False},
        }
