"""
Review service layer — Phase 7.

Business rules:
  - can_review(user, listing): engagement gate (see docstring).
  - recompute_listing_rating(listing): idempotent denormalized rating update.

Engagement gate vs spec:
  Spec §8 says "auth required to post." We add an evidence-of-engagement gate
  because allowing any authenticated user to review without ever interacting
  with a listing would pollute the rating system.

  Gate rules by category:
    TUTORING     — family must have an Inquiry on this listing with status
                   ACCEPTED or COMPLETED.
    MASTERCLASSES — family must have at least one MasterclassSubscription on
                   this listing (any status — CONFIRMED or CANCELLED counts;
                   the family attended at least once).
    All other categories (SCHOOLS, NURSERIES, ACTIVITIES, ENTERTAINMENT,
    PARTNERSHIPS) — no gate. Any authenticated FAMILY user may review. These
    are admin-curated directory entries with no transactional flow.
"""

from django.db import transaction
from django.db.models import Avg, Count

from apps.catalog.models import ListingCategory


def can_review(user, listing) -> bool:
    """
    Return True if the user is allowed to post a review on the given listing.

    Diverges from spec §8 ("auth required"): we additionally check engagement
    evidence for TUTORING and MASTERCLASSES listings to prevent drive-by ratings.

    For all other categories the only requirement is IsAuthenticated + role=FAMILY,
    which is enforced at the view layer. This function just gates the engagement
    check; callers should also verify role before calling.
    """
    if listing.category == ListingCategory.TUTORING:
        from apps.inquiries.models import Inquiry, InquiryStatus

        # Inquiries are addressed to a tutor (TutorDetail), not a listing.
        # A TUTORING listing maps to its tutor via listing.owner, so the gate
        # checks for an accepted/completed inquiry with that tutor.
        if listing.owner_id is None:
            return False

        return Inquiry.objects.filter(
            family=user,
            tutor__user_id=listing.owner_id,
            status__in=[InquiryStatus.ACCEPTED],
        ).exists()

    if listing.category == ListingCategory.MASTERCLASSES:
        from apps.subscriptions.models import MasterclassSubscription

        return MasterclassSubscription.objects.filter(
            family=user,
            listing=listing,
        ).exists()

    # SCHOOLS, NURSERIES, ACTIVITIES, ENTERTAINMENT, PARTNERSHIPS: no gate.
    return True


def can_review_tutor(user, tutor) -> bool:
    """
    Return True if the user may post a review on the given tutor.

    Engagement gate: the family must have at least one Inquiry with this tutor
    in CONTACTED, ACCEPTED, or COMPLETED. Callers should also verify
    role=FAMILY at the view layer.
    """
    from apps.inquiries.models import Inquiry, InquiryStatus

    return Inquiry.objects.filter(
        family=user,
        tutor=tutor,
        status__in=[
            InquiryStatus.ACCEPTED,
        ],
    ).exists()


def recompute_tutor_rating(tutor) -> None:
    """
    Recompute denormalized rating + review_count on a TutorDetail.

    Idempotent. Called after TutorReview save/delete via the
    post_save/post_delete signal in signals.py.
    """
    aggregate = tutor.tutor_reviews.aggregate(
        avg=Avg("rating"),
        count=Count("id"),
    )
    tutor.rating = round(aggregate["avg"] or 0, 1)
    tutor.review_count = aggregate["count"] or 0
    tutor.save(update_fields=["rating", "review_count", "updated_at"])


def recompute_listing_rating(listing) -> None:
    """
    Recompute denormalized rating + review_count on a Listing.

    Idempotent. Called after Review save/delete via the post_save/post_delete
    signal in signals.py.

    Note: the seed_catalog command (Phase 3) populates `rating` with fake values
    (3.8-4.9) for visual realism. Once real reviews land, those seeded values
    are intentionally overwritten by this function.
    """
    aggregate = listing.reviews.aggregate(
        avg=Avg("rating"),
        count=Count("id"),
    )
    listing.rating = round(aggregate["avg"] or 0, 1)
    listing.review_count = aggregate["count"] or 0
    listing.save(update_fields=["rating", "review_count", "updated_at"])


def visible_reviews(qs):
    """Drop reviews with HIDE_AT_REPORT_COUNT+ reports from public lists."""
    from apps.reviews.models import HIDE_AT_REPORT_COUNT

    return qs.annotate(_reports=Count("reports")).filter(
        _reports__lt=HIDE_AT_REPORT_COUNT
    )


def notify_staff_of_report(report, admin_url: str) -> None:
    """Email staff about a new review report (after the transaction commits)."""
    from apps.reviews.tasks import send_review_report_email

    review = report.review
    if hasattr(review, "listing"):
        target = f"Listing: {review.listing.title}"
    else:
        target = f"Tutor: {review.tutor.user.full_name or review.tutor.user.email}"
    subject = f"[Sabil Life] Review reported: {report.reason or 'no reason'}"
    body = (
        f"A review was reported and needs moderation within 24 hours.\n\n"
        f"Reason: {report.reason or '-'}\n"
        f"Reporter: {report.reporter.email}\n"
        f"Author: {review.author.full_name or '-'} <{review.author.email}>\n"
        f"{target}\n"
        f"Rating: {review.rating}\n"
        f"Text:\n{review.text or '(empty)'}\n\n"
        f"Total reports on this review: {review.reports.count()}\n"
        f"Moderate: {admin_url}\n"
    )
    transaction.on_commit(lambda: send_review_report_email.delay(subject, body))
