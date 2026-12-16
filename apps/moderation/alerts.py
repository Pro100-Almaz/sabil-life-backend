"""Reliable email alerts to staff."""

import logging

from django.db import transaction

from apps.moderation.models import StaffAlert
from apps.moderation.tasks import send_staff_alert

logger = logging.getLogger(__name__)


def alert_staff(subject: str, body: str) -> None:
    """
    Save an alert and send it after the transaction commits.

    Call it in the same transaction that saves the report. If the task can't be
    queued, the alert stays saved and resend_unsent_staff_alerts picks it up.
    """
    alert = StaffAlert.objects.create(subject=subject, body=body)

    def queue() -> None:
        try:
            send_staff_alert.delay(alert.pk)
        except Exception:
            logger.exception("Could not queue staff alert %s; will retry.", alert.pk)

    transaction.on_commit(queue)
