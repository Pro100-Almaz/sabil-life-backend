"""Moderation queue: act on reports within 24 hours (App Store 1.2)."""

from datetime import timedelta

from django.contrib import admin, messages
from django.db import transaction
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin
from unfold.decorators import display

from apps.moderation.models import ContentReport, ReportStatus, ReportTargetType
from apps.moderation.services import admin_path, get_target, remove_reported_content
from apps.users.utils import ban_user


class AgeFilter(admin.SimpleListFilter):
    title = _("age")
    parameter_name = "age"

    def lookups(self, request, model_admin):
        return [("new", _("Under 24 hours")), ("overdue", _("Over 24 hours"))]

    def queryset(self, request, queryset):
        cutoff = timezone.now() - timedelta(hours=24)
        if self.value() == "new":
            return queryset.filter(created_at__gt=cutoff)
        if self.value() == "overdue":
            return queryset.filter(created_at__lte=cutoff)
        return queryset


@admin.register(ContentReport)
class ContentReportAdmin(ModelAdmin):
    list_display = (
        "summary",
        "target_type",
        "reason",
        "status_badge",
        "owner",
        "reporter",
        "created_at",
    )
    list_filter = ("status", "target_type", "reason", AgeFilter)
    search_fields = (
        "target_id",
        "content_snapshot",
        "owner__email",
        "reporter__email",
    )
    list_select_related = ("owner", "reporter")
    # Open reports first, longest waiting on top.
    ordering = ("status", "created_at")
    # Only the status can be changed by hand.
    readonly_fields = (
        "target_type",
        "item",
        "content_snapshot",
        "owner",
        "reporter",
        "reason",
        "created_at",
    )
    fields = ("status", *readonly_fields)
    actions = ("remove_content", "ban_owner", "mark_resolved")

    def has_add_permission(self, request) -> bool:
        return False

    def has_ban_permission(self, request) -> bool:
        return request.user.has_perm("users.change_customuser")

    @admin.display(description=_("Content"))
    def summary(self, obj: ContentReport) -> str:
        # The first snapshot line is the title or name.
        return obj.content_snapshot.partition("\n")[0][:80] or obj.target_id

    @display(
        description=_("Status"),
        ordering="status",
        label={ReportStatus.OPEN: "warning", ReportStatus.RESOLVED: "success"},
    )
    def status_badge(self, obj: ContentReport):
        return obj.status, obj.get_status_display()

    @admin.display(description=_("Current item"))
    def item(self, obj: ContentReport) -> str:
        target = get_target(obj)
        if target is None:
            return _("Deleted")
        return format_html('<a href="{}">{}</a>', admin_path(target), target)

    @admin.action(
        description=_("Remove content (hide listing or tutor, delete event)"),
        permissions=["change"],
    )
    def remove_content(self, request, queryset):
        # Several reports can point at the same item.
        items = {
            (report.target_type, report.target_id): report
            for report in queryset.exclude(target_type=ReportTargetType.USER)
        }
        if queryset.filter(target_type=ReportTargetType.USER).exists():
            self.message_user(
                request,
                "Skipped reports about a user: ban them or mark the report resolved.",
                messages.WARNING,
            )
        removed = sum(remove_reported_content(report) for report in items.values())
        if removed:
            self.message_user(request, f"Removed {removed} item(s).", messages.SUCCESS)
        if gone := len(items) - removed:
            self.message_user(
                request,
                f"{gone} item(s) were already removed; their reports are now resolved.",
                messages.WARNING,
            )

    @admin.action(description=_("Ban owner"), permissions=["ban"])
    def ban_owner(self, request, queryset):
        owners = {report.owner for report in queryset.select_related("owner")}
        # Never lock the team out of the admin.
        bannable = {owner for owner in owners if owner and not owner.is_staff}
        with transaction.atomic():
            for owner in bannable:
                ban_user(owner)
        if bannable:
            self.message_user(
                request, f"Banned {len(bannable)} owner(s).", messages.SUCCESS
            )
        if owners - bannable:
            self.message_user(
                request,
                "Skipped reports whose content has no owner or belongs to staff.",
                messages.WARNING,
            )

    @admin.action(description=_("Mark as resolved"), permissions=["change"])
    def mark_resolved(self, request, queryset):
        updated = queryset.update(status=ReportStatus.RESOLVED)
        self.message_user(request, f"Resolved {updated} report(s).", messages.SUCCESS)
