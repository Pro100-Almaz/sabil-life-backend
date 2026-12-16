"""
Review views — Phase 7.

Endpoints:
  GET  /api/v1/listings/{listing_id}/reviews/  — public list (no auth)
  POST /api/v1/listings/{listing_id}/reviews/  — family only, engagement-gated
  GET  /api/v1/reviews/me/                     — own reviews (family)
  PATCH/DELETE /api/v1/reviews/{id}/           — own review only (family)
"""

import logging

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import reverse
from drf_spectacular.utils import extend_schema
from rest_framework import generics, permissions, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.catalog.models import Listing
from apps.moderation.blocks import exclude_blocked
from apps.moderation.models import ReportReason
from apps.providers.models import TutorDetail
from apps.reviews.models import Review, ReviewReport, TutorReview, TutorReviewReport
from apps.reviews.permissions import IsFamily
from apps.reviews.schema import (
    LISTING_REVIEWS_CREATE_SCHEMA,
    LISTING_REVIEWS_LIST_SCHEMA,
    MY_REVIEWS_LIST_SCHEMA,
    REVIEW_DETAIL_SCHEMA,
    TUTOR_REVIEW_DETAIL_SCHEMA,
    TUTOR_REVIEWS_CREATE_SCHEMA,
    TUTOR_REVIEWS_LIST_SCHEMA,
)
from apps.reviews.serializers import (
    ReviewCreateSerializer,
    ReviewListSerializer,
    ReviewUpdateSerializer,
    TutorReviewCreateSerializer,
    TutorReviewListSerializer,
    TutorReviewUpdateSerializer,
)
from apps.reviews.services import notify_staff_of_report, visible_reviews

logger = logging.getLogger(__name__)


class ListingReviewsView(APIView):
    """
    GET  — public list of reviews for a listing (no auth required).
    POST — family creates a review (auth + role=FAMILY required).
    """

    # Hint for drf-spectacular schema generation
    serializer_class = ReviewListSerializer

    def get_permissions(self):
        if self.request.method == "POST":
            return [permissions.IsAuthenticated(), IsFamily()]
        return [permissions.AllowAny()]

    @extend_schema(**LISTING_REVIEWS_LIST_SCHEMA)
    def get(self, request, listing_id, version=None):
        listing = get_object_or_404(
            exclude_blocked(Listing.objects.public(), request.user, "owner"),
            pk=listing_id,
        )
        qs = exclude_blocked(
            visible_reviews(listing.reviews.select_related("author")),
            request.user,
            "author",
        ).order_by("-created_at")

        # Manual pagination using DRF's default paginator
        paginator = self._get_paginator()
        page = paginator.paginate_queryset(qs, request, view=self)
        if page is not None:
            serializer = ReviewListSerializer(page, many=True)
            return paginator.get_paginated_response(serializer.data)

        serializer = ReviewListSerializer(qs, many=True)
        return Response(serializer.data)

    def _get_paginator(self):
        from rest_framework.pagination import PageNumberPagination

        paginator = PageNumberPagination()
        paginator.page_size = 20
        return paginator

    @extend_schema(**LISTING_REVIEWS_CREATE_SCHEMA)
    def post(self, request, listing_id, version=None):
        listing = get_object_or_404(
            exclude_blocked(Listing.objects.public(), request.user, "owner"),
            pk=listing_id,
        )

        serializer = ReviewCreateSerializer(
            data=request.data,
            context={"request": request, "listing": listing},
        )
        if not serializer.is_valid():
            # Detect the duplicate-review case to return 409
            errors = serializer.errors
            non_field = errors.get("non_field_errors", [])
            if any("already reviewed" in str(e) for e in non_field):
                return Response(errors, status=status.HTTP_409_CONFLICT)
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            review = serializer.save()
        except Exception:
            # Fallback: IntegrityError that slipped through validate()
            return Response(
                {"non_field_errors": ["You have already reviewed this listing."]},
                status=status.HTTP_409_CONFLICT,
            )

        logger.info(
            "Family %s posted review %s on listing %s.",
            request.user.email,
            review.id,
            listing_id,
        )
        return Response(ReviewListSerializer(review).data, status=status.HTTP_201_CREATED)


class TutorReviewsView(APIView):
    """
    GET  — public list of reviews for a tutor (no auth required).
    POST — family creates a review (auth + role=FAMILY required), engagement-gated.
    """

    serializer_class = TutorReviewListSerializer

    def get_permissions(self):
        if self.request.method == "POST":
            return [permissions.IsAuthenticated(), IsFamily()]
        return [permissions.AllowAny()]

    @extend_schema(**TUTOR_REVIEWS_LIST_SCHEMA)
    def get(self, request, tutor_id, version=None):
        tutor = get_object_or_404(
            exclude_blocked(TutorDetail.objects.public(), request.user, "user"),
            pk=tutor_id,
        )
        qs = exclude_blocked(
            visible_reviews(tutor.tutor_reviews.select_related("author")),
            request.user,
            "author",
        ).order_by("-created_at")

        paginator = PageNumberPagination()
        paginator.page_size = 20
        page = paginator.paginate_queryset(qs, request, view=self)
        if page is not None:
            serializer = TutorReviewListSerializer(page, many=True)
            return paginator.get_paginated_response(serializer.data)

        serializer = TutorReviewListSerializer(qs, many=True)
        return Response(serializer.data)

    @extend_schema(**TUTOR_REVIEWS_CREATE_SCHEMA)
    def post(self, request, tutor_id, version=None):
        tutor = get_object_or_404(
            exclude_blocked(TutorDetail.objects.public(), request.user, "user"),
            pk=tutor_id,
        )

        serializer = TutorReviewCreateSerializer(
            data=request.data,
            context={"request": request, "tutor": tutor},
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            review = serializer.save()
        except Exception:
            return Response(
                {"detail": "You have already reviewed this tutor."},
                status=status.HTTP_409_CONFLICT,
            )

        logger.info(
            "Family %s posted tutor review %s on tutor %s.",
            request.user.email,
            review.id,
            tutor_id,
        )
        return Response(
            TutorReviewListSerializer(review).data,
            status=status.HTTP_201_CREATED,
        )


class TutorReviewDetailView(APIView):
    """
    PATCH  /api/v1/tutor-reviews/{id}/ — update own tutor review.
    DELETE /api/v1/tutor-reviews/{id}/ — delete own tutor review.

    Returns 404 (not 403) when the review exists but belongs to another user,
    so as not to leak existence information.
    """

    permission_classes = [permissions.IsAuthenticated, IsFamily]
    serializer_class = TutorReviewUpdateSerializer

    @extend_schema(**TUTOR_REVIEW_DETAIL_SCHEMA)
    def patch(self, request, review_id, version=None):
        review = get_object_or_404(TutorReview, id=review_id, author=request.user)
        serializer = TutorReviewUpdateSerializer(review, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        serializer.save()
        logger.info("Family %s updated tutor review %s.", request.user.email, id)
        return Response(TutorReviewListSerializer(review).data)

    @extend_schema(**TUTOR_REVIEW_DETAIL_SCHEMA)
    def delete(self, request, review_id, version=None):
        review = get_object_or_404(TutorReview, id=review_id, author=request.user)
        review.delete()
        logger.info("Family %s deleted tutor review %s.", request.user.email, id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MyReviewsView(generics.ListAPIView):
    """GET /api/v1/reviews/me/ — list own reviews across all listings."""

    serializer_class = ReviewListSerializer
    permission_classes = [permissions.IsAuthenticated, IsFamily]
    # Prevents drf-spectacular from calling get_queryset() without a real user
    queryset = Review.objects.none()

    @extend_schema(**MY_REVIEWS_LIST_SCHEMA)
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        return (
            Review.objects.filter(author=self.request.user)
            .select_related("author")
            .order_by("-created_at")
        )


class ReviewDetailView(APIView):
    """
    PATCH  /api/v1/reviews/{id}/ — update own review.
    DELETE /api/v1/reviews/{id}/ — delete own review.

    Returns 404 (not 403) when the review exists but belongs to another user,
    so as not to leak existence information.
    """

    permission_classes = [permissions.IsAuthenticated, IsFamily]
    # Hint for drf-spectacular schema generation
    serializer_class = ReviewUpdateSerializer

    @extend_schema(**REVIEW_DETAIL_SCHEMA)
    def patch(self, request, review_id, version=None):
        review = get_object_or_404(Review, pk=review_id, author=request.user)
        serializer = ReviewUpdateSerializer(review, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        serializer.save()
        logger.info("Family %s updated review %s.", request.user.email, review_id)
        return Response(ReviewListSerializer(review).data)

    @extend_schema(**REVIEW_DETAIL_SCHEMA)
    def delete(self, request, review_id, version=None):
        review = get_object_or_404(Review, pk=review_id, author=request.user)
        review.delete()
        logger.info("Family %s deleted review %s.", request.user.email, review_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class _BaseReportView(APIView):
    """
    POST {"reason": "<key>"} — report a review. One report per (review, reporter);
    a repeat report updates the stored reason. Staff are emailed about new reports
    and the first time a repeat changes the reason to "blocked_user".
    """

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "report"
    review_model: type[Review] | type[TutorReview]
    report_model: type[ReviewReport] | type[TutorReviewReport]

    @transaction.atomic
    def post(self, request, review_id, version=None):
        review = get_object_or_404(self.review_model, pk=review_id)
        # Collapse whitespace: a line break would make the email subject invalid.
        reason = " ".join(str(request.data.get("reason") or "").split())[:32]
        is_block = reason == ReportReason.BLOCKED_USER
        report, created = self.report_model.objects.select_for_update().get_or_create(
            review=review,
            reporter=request.user,
            defaults={"reason": reason, "block_alerted": is_block},
        )
        first_block = is_block and not report.block_alerted
        if not created and reason and (report.reason != reason or first_block):
            report.reason = reason
            report.block_alerted = report.block_alerted or is_block
            report.save(update_fields=["reason", "block_alerted"])
        if created or first_block:
            admin_url = request.build_absolute_uri(
                reverse(
                    f"admin:reviews_{review._meta.model_name}_change",
                    args=[review.pk],
                )
            )
            notify_staff_of_report(report, admin_url)
        return Response(
            {
                "detail": "Review reported.",
                "report_count": review.reports.count(),
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class ReviewReportView(_BaseReportView):
    review_model = Review
    report_model = ReviewReport


class TutorReviewReportView(_BaseReportView):
    review_model = TutorReview
    report_model = TutorReviewReport
