import logging

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from apps.catalog.models import Event, Listing, ListingStatus
from apps.moderation.models import (
    ContentReport,
    ReportReason,
    ReportStatus,
    ReportTargetType,
)
from apps.notifications.tasks import notify_review_result
from apps.providers.models import TutorDetail, TutorStatus
from apps.reviews.tasks import send_review_report_email
from apps.users.models import UserRole

logger = logging.getLogger(__name__)

ReportTarget = Listing | Event | TutorDetail

REMOVAL_COMMENT = (
    "It was removed after a user report because it breaks our content rules. "
    "Please correct it before submitting it again."
)


def _public_targets(target_type: str) -> QuerySet:
    """Content anyone can see; mirrors the public views in apps.catalog."""
    if target_type == ReportTargetType.LISTING:
        return Listing.objects.public().select_related("owner")
    if target_type == ReportTargetType.EVENT:
        return Event.objects.filter(listing__in=Listing.objects.public()).select_related(
            "listing__owner"
        )
    return TutorDetail.objects.filter(
        user__roles__name=UserRole.TUTOR,
        user__is_active=True,
        deleted_at__isnull=True,
        status=TutorStatus.ACTIVE,
    ).select_related("user")


def get_public_target(target_type: str, target_id: str) -> ReportTarget | None:
    """Return the publicly visible target, or None if unknown or malformed."""
    try:
        return _public_targets(target_type).filter(pk=target_id).first()
    except ValueError, ValidationError:
        return None


def submit_report(
    *, reporter, target_type: str, target: ReportTarget, reason: str
) -> tuple[ContentReport, bool, bool]:
    """
    Store a report and return (report, created, needs_alert).

    One report per (target, reporter): a repeat updates the reason. Staff are
    alerted for new reports, and when a repeat reopens a resolved one or changes the
    reason to BLOCKED_USER.
    """
    owner, snapshot = _describe(target)
    with transaction.atomic():
        report, created = ContentReport.objects.select_for_update().get_or_create(
            target_type=target_type,
            # The canonical pk, so differently formatted UUIDs can't duplicate.
            target_id=str(target.pk),
            reporter=reporter,
            defaults={"reason": reason, "owner": owner, "content_snapshot": snapshot},
        )
        reopened = report.status == ReportStatus.RESOLVED
        now_blocked = reason == ReportReason.BLOCKED_USER and report.reason != reason
        if not created:
            report.reason = reason
            if reopened:
                report.status = ReportStatus.OPEN
                report.created_at = timezone.now()
                report.owner = owner
                report.content_snapshot = snapshot
            report.save()
    return report, created, created or reopened or now_blocked


def admin_path(target: ReportTarget) -> str:
    """Admin page for the target. Events have none, so use their listing's."""
    if isinstance(target, TutorDetail):
        return reverse("admin:providers_tutordetail_change", args=[target.pk])
    listing_id = target.listing_id if isinstance(target, Event) else target.pk
    return reverse("admin:catalog_listing_change", args=[listing_id])


def reports_path(report: ContentReport) -> str:
    """Moderation queue filtered to every report on the same item."""
    query = urlencode({"q": report.target_id})
    return f"{reverse('admin:moderation_contentreport_changelist')}?{query}"


def _describe(target: ReportTarget) -> tuple:
    """Return (owner, text) of the content, one "Label: value" line per field."""
    if isinstance(target, TutorDetail):
        owner = target.user
        content = {
            "Name": target.user.full_name,
            "Bio": target.bio,
            "Credentials": target.credentials,
            "LinkedIn": target.linkedin_url,
        }
    elif isinstance(target, Event):
        owner = target.listing.owner
        content = {
            "Title": target.title,
            "Listing": target.listing.title,
            "Description": target.description,
            "Location": target.location,
            "Registration URL": target.registration_url,
        }
    else:
        owner = target.owner
        content = {
            "Title": target.title,
            "Subtitle": target.subtitle,
            "Description": target.description,
            "Highlights": ", ".join(str(h) for h in target.highlights),
        }
    return owner, "\n".join(f"{key}: {text or '-'}" for key, text in content.items())


def notify_staff_of_content_report(
    report: ContentReport, *, reports_url: str, item_url: str
) -> None:
    """Email staff about a report (after the transaction commits)."""
    owner = report.owner
    label = report.get_target_type_display()
    owner_line = f"{owner.full_name or '-'} <{owner.email}>" if owner else "- (no owner)"
    total = ContentReport.objects.filter(
        target_type=report.target_type, target_id=report.target_id
    ).count()
    subject = f"[Sabil Life] {label} reported: {report.reason}"
    body = (
        f"Content was reported and needs moderation within 24 hours.\n\n"
        f"Type: {label} ({report.target_id})\n"
        f"Reason: {report.reason}\n"
        f"Reporter: {report.reporter.email}\n"
        f"Owner: {owner_line}\n\n"
        f"{report.content_snapshot}\n\n"
        f"Total reports on this item: {total}\n"
        f"Moderate: {reports_url}\n"
        f"View item: {item_url}\n"
    )
    transaction.on_commit(lambda: send_review_report_email.delay(subject, body))


def get_target(report: ContentReport) -> ReportTarget | None:
    """Return the reported item, public or not, or None if it was deleted."""
    model = {
        ReportTargetType.LISTING: Listing,
        ReportTargetType.EVENT: Event,
        ReportTargetType.TUTOR_PROFILE: TutorDetail,
    }[ReportTargetType(report.target_type)]
    return model.objects.filter(pk=report.target_id).first()


@transaction.atomic
def remove_reported_content(report: ContentReport) -> bool:
    """
    Take the reported item out of public view and resolve all reports on it.

    Listings become REJECTED: provider edits can only send them back to review.
    Tutor profiles become DELETED, which tutors cannot undo through the API.
    Events have no status, so they are deleted.

    Returns False if the item was already gone.
    """
    target = get_target(report)
    removed = target is not None
    if isinstance(target, Event):
        target.delete()
    elif isinstance(target, TutorDetail):
        target.status = TutorStatus.DELETED
        target.save(update_fields=["status", "updated_at"])
    elif isinstance(target, Listing):
        removed = target.status != ListingStatus.REJECTED
        if removed:
            target.status = ListingStatus.REJECTED
            target.comment = REMOVAL_COMMENT
            target.save(update_fields=["status", "comment", "updated_at"])
            listing_id = str(target.pk)
            transaction.on_commit(
                lambda: notify_review_result.delay(listing_id, REMOVAL_COMMENT)
            )
    ContentReport.objects.filter(
        target_type=report.target_type, target_id=report.target_id
    ).update(status=ReportStatus.RESOLVED)
    logger.info("Moderated %s %s.", report.target_type, report.target_id)
    return removed
