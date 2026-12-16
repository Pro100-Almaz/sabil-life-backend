from django.db import transaction
from django.utils import timezone
from knox.models import AuthToken


def get_errors(e: Exception) -> list:
    """
    Extracts error messages from a ValidationError or similar exception.
    Args:
        e (Exception): The exception to extract errors from.
    Returns:
        list: A list of error messages.
    """
    errors = []

    for err in e.error_list:
        if hasattr(err, "messages"):
            errors.extend(err.messages)
        else:
            errors.append(str(err))

    return errors


@transaction.atomic
def ban_user(user) -> None:
    """Block sign-in, end every session and reject pending ownership requests."""
    from apps.providers.models import ListingOwnershipRequest, StatusChoices

    user.is_active = False
    user.banned_at = timezone.now()
    user.save(update_fields=["is_active", "banned_at"])
    ListingOwnershipRequest.objects.filter(
        user=user, status=StatusChoices.PENDING
    ).update(
        status=StatusChoices.REJECTED,
        comment="The requester was banned.",
        updated_at=timezone.now(),
    )
    # Knox already rejects inactive users; deleting tokens is belt and braces.
    AuthToken.objects.filter(user=user).delete()
