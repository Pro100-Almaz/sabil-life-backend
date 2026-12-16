import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from apps.core.tasks import BaseTaskWithRetry
from apps.moderation.models import StaffAlert

logger = logging.getLogger(__name__)


@shared_task(bind=True, base=BaseTaskWithRetry)
def send_staff_alert(self, alert_id: int) -> None:
    """Email one alert to all active staff, then delete it."""
    with transaction.atomic():
        # The lock stops the periodic resend from emailing the same alert twice.
        alert = (
            StaffAlert.objects.select_for_update(skip_locked=True)
            .filter(pk=alert_id)
            .first()
        )
        if alert is None:
            return
        recipients = list(
            get_user_model()
            .objects.filter(is_staff=True, is_active=True)
            .values_list("email", flat=True)
        )
        if not recipients:
            logger.warning("Staff alert %s not sent: no active staff users.", alert_id)
            return
        send_mail(alert.subject, alert.body, settings.DEFAULT_FROM_EMAIL, recipients)
        alert.delete()
    logger.info("Staff alert %s sent to %d staff user(s).", alert_id, len(recipients))


@shared_task(bind=True, base=BaseTaskWithRetry)
def resend_unsent_staff_alerts(self) -> None:
    """Queue alerts that are still unsent, e.g. because the broker was down."""
    cutoff = timezone.now() - timedelta(minutes=5)
    for alert_id in StaffAlert.objects.filter(created_at__lt=cutoff).values_list(
        "pk", flat=True
    ):
        send_staff_alert.delay(alert_id)
