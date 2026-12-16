"""
Inquiry service layer — state machine lives here, not in views.

All business logic for creating and transitioning inquiries is centralised so
that views stay thin and the transitions are easy to unit-test in isolation.
"""

from django.conf import settings

from apps.inquiries.models import Inquiry, InquiryStatus
from apps.moderation.blocks import has_blocked
from apps.notifications.tasks import notify_inquiry_result
from apps.providers.models import TutorDetail, TutorStatus

# Statuses a TUTOR is allowed to move an inquiry into.
TUTOR_SETTABLE_STATUSES: frozenset[str] = frozenset(
    {
        InquiryStatus.ACCEPTED,
        InquiryStatus.DECLINED,
    }
)


class InvalidTransition(Exception):
    """Raised when an inquiry transition is not permitted by the state machine."""


# ---------------------------------------------------------------------------
# Valid transitions: {current_status: frozenset of allowed next statuses}
# ---------------------------------------------------------------------------
_ALLOWED: dict[str, frozenset[str]] = {
    InquiryStatus.PENDING: frozenset(
        {
            InquiryStatus.ACCEPTED,
            InquiryStatus.DECLINED,
            InquiryStatus.CANCELLED,
        }
    ),
    InquiryStatus.ACCEPTED: frozenset({InquiryStatus.CANCELLED}),
    InquiryStatus.DECLINED: frozenset(),
    InquiryStatus.CANCELLED: frozenset(),
}


def create_inquiry(family, tutor: TutorDetail, message: str) -> Inquiry:
    """
    Create a new Inquiry addressed to a tutor.

    Validates:
    - tutor profile is public and accepting inquiries.
    - neither side has blocked the other.

    No duplicate-prevention: families may re-inquire after a DECLINED or
    CANCELLED inquiry.
    """
    if (
        tutor.deleted_at is not None
        or tutor.status != TutorStatus.ACTIVE
        or not tutor.user.is_active
        # Same message as above: never tell a family that the tutor blocked them.
        or has_blocked(tutor.user, family)
        or has_blocked(family, tutor.user)
    ):
        raise ValueError("This tutor is no longer available.")

    inquiry = Inquiry.objects.create(
        family=family,
        tutor=tutor,
        message=message,
        status=InquiryStatus.PENDING,
    )

    notify_inquiry_result.delay(inquiry.id)

    return inquiry


def transition(inquiry: Inquiry, action: str, *, actor) -> Inquiry:
    """
    Transition an inquiry to a new status via a named action.

    action is the target status string (e.g. "CONTACTED", "ACCEPTED").
    actor is the user performing the transition (used for future audit logging).

    Raises InvalidTransition if the transition is not permitted.
    """
    allowed = _ALLOWED.get(inquiry.status, frozenset())
    if action not in allowed:
        raise InvalidTransition(
            f"Cannot transition inquiry from {inquiry.status!r} to {action!r}. "
            f"Allowed next statuses: {sorted(allowed) or 'none (terminal state)'}."
        )
    inquiry.status = action
    inquiry.save(update_fields=["status", "updated_at"])
    # Phase 6 stopgap: auto-reveal contact on accept when billing gate is off.
    # When BILLING_GATE_ENABLED=True (production with billing live) this block
    # is skipped and billing.services.on_inquiry_accepted() handles reveal.
    # See docs/PHASE_6_BILLING.md.
    if action == InquiryStatus.ACCEPTED and not settings.BILLING_GATE_ENABLED:
        inquiry.contact_revealed = True
        inquiry.save(update_fields=["contact_revealed", "updated_at"])

    notify_inquiry_result.delay(inquiry.id)
    return inquiry
