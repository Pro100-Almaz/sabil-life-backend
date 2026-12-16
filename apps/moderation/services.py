from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.urls import reverse

from apps.catalog.models import Event, Listing, ListingStatus
from apps.moderation.models import ContentReport, ReportStatus, ReportTargetType
from apps.providers.models import TutorDetail, TutorStatus
from apps.reviews.tasks import send_review_report_email
from apps.users.models import UserRole

ReportTarget = Listing | Event | TutorDetail


def _public_targets(target_type: str) -> QuerySet:
    """Content anyone can see; mirrors the public views in apps.catalog."""
    if target_type == ReportTargetType.LISTING:
        return Listing.objects.filter(status=ListingStatus.ACTIVE).select_related("owner")
    if target_type == ReportTargetType.EVENT:
        return Event.objects.filter(listing__status=ListingStatus.ACTIVE).select_related(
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
    alerted for new reports and when a repeat reopens a resolved one.
    """
    with transaction.atomic():
        report, created = ContentReport.objects.select_for_update().get_or_create(
            target_type=target_type,
            # The canonical pk, so differently formatted UUIDs can't duplicate.
            target_id=str(target.pk),
            reporter=reporter,
            defaults={"reason": reason},
        )
        reopened = report.status == ReportStatus.RESOLVED
        if not created:
            report.reason = reason
            report.status = ReportStatus.OPEN
            report.save(update_fields=["reason", "status"])
    return report, created, created or reopened


def admin_path(target: ReportTarget) -> str:
    """Admin page for the target. Events have none, so use their listing's."""
    if isinstance(target, TutorDetail):
        return reverse("admin:providers_tutordetail_change", args=[target.pk])
    listing_id = target.listing_id if isinstance(target, Event) else target.pk
    return reverse("admin:catalog_listing_change", args=[listing_id])


def _describe(target: ReportTarget) -> tuple:
    """Return (owner, {label: text}) for the alert email."""
    if isinstance(target, TutorDetail):
        return target.user, {
            "Name": target.user.full_name,
            "Bio": target.bio,
            "Credentials": target.credentials,
            "LinkedIn": target.linkedin_url,
        }
    if isinstance(target, Event):
        return target.listing.owner, {
            "Title": target.title,
            "Listing": target.listing.title,
            "Description": target.description,
            "Location": target.location,
            "Registration URL": target.registration_url,
        }
    return target.owner, {
        "Title": target.title,
        "Subtitle": target.subtitle,
        "Description": target.description,
        "Highlights": ", ".join(str(h) for h in target.highlights),
    }


def notify_staff_of_content_report(
    report: ContentReport, target: ReportTarget, admin_url: str
) -> None:
    """Email staff about a report (after the transaction commits)."""
    owner, content = _describe(target)
    label = report.get_target_type_display()
    owner_line = f"{owner.full_name or '-'} <{owner.email}>" if owner else "- (no owner)"
    total = ContentReport.objects.filter(
        target_type=report.target_type, target_id=report.target_id
    ).count()
    content_lines = "\n".join(f"{key}: {text or '-'}" for key, text in content.items())
    subject = f"[Sabil Life] {label} reported: {report.reason}"
    body = (
        f"Content was reported and needs moderation within 24 hours.\n\n"
        f"Type: {label} ({report.target_id})\n"
        f"Reason: {report.reason}\n"
        f"Reporter: {report.reporter.email}\n"
        f"Owner: {owner_line}\n\n"
        f"{content_lines}\n\n"
        f"Total reports on this item: {total}\n"
        f"Moderate: {admin_url}\n"
    )
    transaction.on_commit(lambda: send_review_report_email.delay(subject, body))
