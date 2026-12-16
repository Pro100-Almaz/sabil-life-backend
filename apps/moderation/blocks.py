"""Helpers that keep blocked users away from the person who blocked them."""

from django.db.models import QuerySet

from apps.moderation.models import UserBlock


def has_blocked(blocker, blocked) -> bool:
    return UserBlock.objects.filter(blocker=blocker, blocked=blocked).exists()


def exclude_blocked[Q: QuerySet](qs: Q, user, owner_field: str) -> Q:
    """
    Drop rows whose `owner_field` is a user that `user` has blocked.

    Rows without an owner are kept, and anonymous users see everything.
    """
    if user is None or not user.is_authenticated:
        return qs
    blocked = UserBlock.objects.filter(blocker=user).values("blocked")
    return qs.exclude(**{f"{owner_field}__in": blocked})
