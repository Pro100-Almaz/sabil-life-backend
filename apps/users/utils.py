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


def ban_user(user) -> None:
    """Block sign-in and end every active session."""
    user.is_active = False
    user.save(update_fields=["is_active"])
    # Knox already rejects inactive users; deleting tokens is belt and braces.
    AuthToken.objects.filter(user=user).delete()
