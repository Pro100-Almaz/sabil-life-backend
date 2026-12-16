import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class ListingCategory(models.TextChoices):
    SCHOOLS = "SCHOOLS", _("Schools")
    NURSERIES = "NURSERIES", _("Nurseries")
    ACTIVITIES = "ACTIVITIES", _("Activities")
    ENTERTAINMENT = "ENTERTAINMENT", _("Entertainment")
    TUTORING = "TUTORING", _("Tutoring")
    MASTERCLASSES = "MASTERCLASSES", _("Masterclasses")
    PARTNERSHIPS = "PARTNERSHIPS", _("Partnerships")


class ListingStatus(models.TextChoices):
    DRAFT = "DRAFT", _("Draft")
    PENDING = "PENDING", _("Pending")
    ACTIVE = "ACTIVE", _("Active")
    REJECTED = "REJECTED", _("Rejected")


class MasterclassEventType(models.TextChoices):
    ONE_TIME = "ONE_TIME", _("One-time event")
    ONGOING = "ONGOING", _("Ongoing masterclass")


class ListingClientStatus(models.TextChoices):
    PENDING = "PENDING", _("Pending")
    ACCEPTED = "ACCEPTED", _("Accepted")
    REJECTED = "REJECTED", _("Rejected")


class ListingContactType(models.TextChoices):
    PHONE = "PHONE", _("Phone")
    EMAIL = "EMAIL", _("Email")
    WEBSITE = "WEBSITE", _("Website")
    WHATSAPP = "WHATSAPP", _("WhatsApp")
    INSTAGRAM = "INSTAGRAM", _("Instagram")
    TELEGRAM = "TELEGRAM", _("Telegram")


class ListingTagGroup(models.Model):
    name = models.CharField(_("name"), max_length=200)
    category = models.CharField(
        _("category"),
        max_length=200,
        choices=ListingCategory.choices,
        db_index=True,
    )
    order = models.PositiveBigIntegerField(default=0)

    class Meta:
        ordering = ["category", "order", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["name", "category"],
                name="unique_group_per_category",
            )
        ]

    def __str__(self):
        return f"{self.name} {self.category}"


class ListingTag(models.Model):
    name = models.CharField(_("name"), max_length=200)
    category = models.CharField(
        _("category"),
        max_length=200,
        choices=ListingCategory.choices,
        db_index=True,
    )
    group = models.ForeignKey(
        ListingTagGroup,
        related_name="tags",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    order = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = _("listing tag")
        verbose_name_plural = _("listing tags")
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["name", "category"],
                name="unique_tag_per_category",
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.category})"


class ListingQuerySet(models.QuerySet):
    def public(self) -> "ListingQuerySet":
        """
        Listings anyone may see: ACTIVE and not owned by a banned user.

        Listings without an owner, or whose owner closed their own account, stay
        public. See CustomUser.is_banned.
        """
        return self.filter(
            models.Q(owner__isnull=True)
            | models.Q(owner__is_active=True)
            | models.Q(owner__deleted_at__isnull=False, owner__banned_at__isnull=True),
            status=ListingStatus.ACTIVE,
        )


class Listing(models.Model):
    objects = ListingQuerySet.as_manager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200)
    category = models.CharField(
        max_length=32,
        choices=ListingCategory.choices,
        db_index=True,
    )
    tags = models.ManyToManyField(
        ListingTag,
        related_name="listings",
        blank=True,
    )
    subtitle = models.CharField(max_length=300, blank=True)
    neighborhood = models.CharField(max_length=120, blank=True)
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    price_from_qar = models.PositiveIntegerField(default=0)
    age_groups = models.JSONField(default=list, blank=True)
    description = models.TextField(blank=True)
    highlights = models.JSONField(default=list, blank=True)
    rating = models.DecimalField(max_digits=2, decimal_places=1, default=Decimal("0.0"))
    review_count = models.PositiveIntegerField(default=0)
    is_featured = models.BooleanField(default=False, db_index=True)
    status = models.CharField(
        max_length=16,
        choices=ListingStatus.choices,
        default=ListingStatus.DRAFT,
        db_index=True,
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="listings",
    )
    comment = models.TextField(blank=True)
    is_online = models.BooleanField(default=False)
    meeting_url = models.URLField(blank=True, default="")
    registration_url = models.URLField(blank=True, default="")
    event_type = models.CharField(
        max_length=16,
        choices=MasterclassEventType.choices,
        default=MasterclassEventType.ONGOING,
    )
    starts_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # --- Phase 5 private fields (never exposed on public catalog endpoints) ---
    session_schedule = models.TextField(blank=True, default="")
    exact_address = models.TextField(blank=True, default="")
    materials_required = models.JSONField(default=list, blank=True)
    # -------------------------------------------------------------------------
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_featured", "-created_at"]
        indexes = [
            models.Index(
                fields=["category", "event_type", "status", "starts_at"],
                name="listing_expiry_idx",
            )
        ]

    def __str__(self) -> str:
        return f"{self.title} ({self.category})"


class ListingContact(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    listing = models.ForeignKey(
        Listing,
        on_delete=models.CASCADE,
        related_name="contacts",
    )
    contact_type = models.CharField(
        max_length=16,
        choices=ListingContactType.choices,
    )
    value = models.CharField(max_length=500)
    label = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["listing", "contact_type", "value"],
                name="unique_contact_per_listing",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_contact_type_display()}: {self.value}"


class ListingClient(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="listing_requests",
    )
    listing = models.ForeignKey(
        Listing,
        on_delete=models.CASCADE,
        related_name="clients",
    )
    status = models.CharField(
        choices=ListingClientStatus.choices,
        default=ListingClientStatus.PENDING,
        max_length=40,
    )
    comment = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "listing"],
                name="unique_listing_client_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} → {self.listing} ({self.status})"


class ListingImage(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    listing = models.ForeignKey(Listing, on_delete=models.CASCADE, related_name="images")
    key = models.CharField(max_length=512, unique=True)  # identity
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["listing", "position"],
                name="unique_listing_image",
            )
        ]

    def __str__(self):
        return self.key


class Event(models.Model):
    """A publicly published event belonging to exactly one listing."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    listing = models.ForeignKey(Listing, on_delete=models.CASCADE, related_name="events")
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    location = models.CharField(max_length=500, blank=True)
    registration_url = models.URLField(blank=True)
    published_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__isnull=True)
                | models.Q(ends_at__gt=models.F("starts_at")),
                name="event_ends_after_start",
            ),
        ]

    def __str__(self):
        return self.title
