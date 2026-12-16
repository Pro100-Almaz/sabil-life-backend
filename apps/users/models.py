import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.users.enums import UserRole
from apps.users.managers import CustomUserManager


class Role(models.Model):
    name = models.CharField(
        _("name"),
        max_length=20,
        choices=UserRole.choices,
        unique=True,
    )

    class Meta:
        verbose_name = _("role")
        verbose_name_plural = _("roles")

    def __str__(self) -> str:
        return self.name


class CustomUser(AbstractUser):
    # Keep Django's integer primary key for existing relations and auth tables.
    # ``uuid`` is the stable identifier exposed outside the backend.
    uuid = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
        db_index=True,
    )
    username = None
    email = models.EmailField(_("email address"), unique=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = CustomUserManager()

    full_name = models.CharField(_("full name"), max_length=255, blank=True, default="")
    role = models.CharField(
        _("legacy role"),
        max_length=20,
        choices=UserRole.choices,
        default=UserRole.FAMILY,
    )
    roles = models.ManyToManyField(
        Role,
        related_name="users",
        blank=True,
        verbose_name=_("roles"),
    )
    phone = models.CharField(_("phone"), max_length=32, blank=True, default="")
    home_lat = models.FloatField(_("home latitude"), null=True, blank=True)
    home_lng = models.FloatField(_("home longitude"), null=True, blank=True)
    is_verified = models.BooleanField(
        _("verified"),
        default=False,
        help_text=_(
            "Providers must be verified by an admin before publishing listings. "
            "Families are verified on registration."
        ),
    )
    deleted_at = models.DateTimeField(_("deleted at"), null=True, blank=True)

    banned_at = models.DateTimeField(
        _("banned at"),
        null=True,
        blank=True,
        help_text=_(
            "Set when a moderator bans the user. To lift a ban, tick Active; for a "
            "closed account, clear this date instead."
        ),
    )

    @property
    def is_banned(self) -> bool:
        """
        Deactivated by staff, as opposed to closing their own account.

        Closed accounts are inactive anyway, so only `banned_at` marks them as banned.
        ListingQuerySet.public() applies the same rule.
        """
        return not self.is_active and (
            self.deleted_at is None or self.banned_at is not None
        )

    def _get_role_names(self) -> set[str]:
        if not hasattr(self, "_role_names_cache"):
            self._role_names_cache = set(self.roles.values_list("name", flat=True))
        return self._role_names_cache

    def has_role(self, role_name: str) -> bool:
        role_names = self._get_role_names()
        if role_name in role_names:
            return True
        # MANAGER inherits every role except ADMIN
        if role_name != UserRole.ADMIN and UserRole.MANAGER in role_names:
            return True
        return False

    def has_any_role(self, *role_names: str) -> bool:
        return any(self.has_role(r) for r in role_names)

    @property
    def is_provider(self) -> bool:
        return self.has_any_role(UserRole.TUTOR, UserRole.MASTERCLASS)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Sync legacy role field → M2M for backward compatibility
        if self.role:
            role_obj, _ = Role.objects.get_or_create(name=self.role)
            self.roles.add(role_obj)
            if hasattr(self, "_role_names_cache"):
                del self._role_names_cache

    def __str__(self):
        return self.email
