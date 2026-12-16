"""
Reports on provider content (listings, events, tutor profiles) and user blocks.

Review reports live in apps.reviews (ReviewReport / TutorReviewReport).
"""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class ReportTargetType(models.TextChoices):
    LISTING = "listing", _("Listing")
    EVENT = "event", _("Event")
    TUTOR_PROFILE = "tutor_profile", _("Tutor profile")
    # Filed by the server when someone is blocked; not accepted by POST /reports/.
    USER = "user", _("User")


class ReportReason(models.TextChoices):
    """Keys match the mobile app's report sheet (`ReportReason` in Flutter)."""

    SPAM = "spam", _("Spam")
    OFFENSIVE = "offensive", _("Offensive")
    HARASSMENT = "harassment", _("Harassment")
    SEXUAL = "sexual", _("Sexual content")
    FALSE_INFO = "falseInfo", _("False information")
    OTHER = "other", _("Other")
    BLOCKED_USER = "blocked_user", _("User blocked")


class ReportStatus(models.TextChoices):
    OPEN = "OPEN", _("Open")
    RESOLVED = "RESOLVED", _("Resolved")


class ContentReport(models.Model):
    target_type = models.CharField(max_length=16, choices=ReportTargetType.choices)
    # Not a foreign key: targets have UUID or integer ids, and the report must
    # outlive content that moderators delete.
    target_id = models.CharField(max_length=36)
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="content_reports",
    )
    # Owner and text as they were when reported, so moderators can still judge the
    # report and ban the owner after the content is edited, removed or transferred.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="content_reports_received",
    )
    content_snapshot = models.TextField(blank=True)
    reason = models.CharField(max_length=32, choices=ReportReason.choices)
    status = models.CharField(
        max_length=16,
        choices=ReportStatus.choices,
        default=ReportStatus.OPEN,
        db_index=True,
    )
    # Staff are alerted about a block only once per report, however often the
    # reason changes back and forth.
    block_alerted = models.BooleanField(default=False, editable=False)
    # Restarted when a repeat reopens a resolved report: the 24-hour clock runs
    # from here.
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["target_type", "target_id", "reporter"],
                name="unique_content_report_per_user",
            )
        ]

    def __str__(self) -> str:
        return f"ContentReport({self.target_type} {self.target_id}, {self.reason})"


class StaffAlert(models.Model):
    """
    An email to staff that hasn't been sent yet; deleted once it has.

    Saved together with the report it is about, so an unavailable task queue or
    mail server can only delay an alert, never lose it.
    """

    subject = models.CharField(max_length=255)
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.subject


class UserBlock(models.Model):
    """`blocker` no longer sees anything published by `blocked`."""

    blocker = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="blocks",
    )
    blocked = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="blocked_by",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["blocker", "blocked"], name="unique_user_block"
            ),
            models.CheckConstraint(
                condition=~models.Q(blocker=models.F("blocked")),
                name="user_block_no_self",
            ),
        ]

    def __str__(self) -> str:
        return f"UserBlock({self.blocker_id} -> {self.blocked_id})"
