import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from apps.catalog.models import Event, Listing, ListingCategory, ListingStatus
from apps.moderation.models import ContentReport, ReportStatus, StaffAlert
from apps.moderation.tasks import resend_unsent_staff_alerts
from apps.providers.models import TutorDetail, TutorStatus
from apps.users.models import Role, UserRole

User = get_user_model()


def _user(email, **extra):
    return User.objects.create_user(email=email, password="pass1234!", **extra)


@pytest.mark.django_db
class TestContentReports:
    @pytest.fixture(autouse=True)
    def _setup(self, django_capture_on_commit_callbacks):
        self.capture = django_capture_on_commit_callbacks
        self.url = reverse("v1:content-report")
        self.reporter = _user("reporter@test.com")
        self.owner = _user("owner@test.com", full_name="Olga Owner")
        self.owner.roles.add(Role.objects.get_or_create(name=UserRole.TUTOR)[0])
        User.objects.create_superuser(email="mod@test.com", password="pass1234!")
        self.listing = Listing.objects.create(
            title="Art studio",
            description="Listing text",
            highlights=["Small groups"],
            category=ListingCategory.MASTERCLASSES,
            status=ListingStatus.ACTIVE,
            owner=self.owner,
        )
        self.event = Event.objects.create(
            listing=self.listing,
            title="Open day",
            description="Event text",
            starts_at=timezone.now() + timedelta(days=1),
        )
        self.tutor = TutorDetail.objects.create(user=self.owner, bio="Tutor bio")
        self.client = APIClient()
        self.client.force_authenticate(self.reporter)

    def _post(self, target_type="listing", target_id=None, reason="spam"):
        target_id = self.listing.pk if target_id is None else target_id
        with self.capture(execute=True):
            return self.client.post(
                self.url,
                {"target_type": target_type, "target_id": target_id, "reason": reason},
                format="json",
            )

    def test_authentication_is_required(self):
        self.client.force_authenticate(None)

        assert self._post().status_code == 401
        assert not ContentReport.objects.exists()

    @pytest.mark.parametrize(
        ("target_type", "attr", "text", "admin_model"),
        [
            ("listing", "listing", "Listing text", "catalog/listing"),
            ("event", "event", "Event text", "catalog/listing"),
            ("tutor_profile", "tutor", "Tutor bio", "providers/tutordetail"),
        ],
    )
    def test_report_is_stored_and_emailed(self, target_type, attr, text, admin_model):
        target = getattr(self, attr)

        response = self._post(target_type, target.pk, "offensive")

        assert response.status_code == 201
        assert response.json() == {"detail": "Content reported."}
        report = ContentReport.objects.get()
        assert (report.target_type, report.target_id) == (target_type, str(target.pk))
        assert (report.reporter, report.reason) == (self.reporter, "offensive")
        assert report.status == ReportStatus.OPEN
        assert report.owner == self.owner
        assert text in report.content_snapshot

        (message,) = mail.outbox
        assert message.to == ["mod@test.com"]
        assert "offensive" in message.subject
        admin_pk = self.listing.pk if attr == "event" else target.pk
        for expected in (
            text,
            "reporter@test.com",
            "Olga Owner <owner@test.com>",
            f"/admin-panel/{admin_model}/{admin_pk}/change/",
            f"target_type__exact={target_type}&target_id__exact={target.pk}",
        ):
            assert expected in message.body

    def test_repeat_updates_reason_without_second_email(self):
        self._post(reason="spam")
        # Same UUID in another format must not create a second report.
        response = self._post(target_id=self.listing.pk.hex.upper(), reason="other")

        assert response.status_code == 200
        assert ContentReport.objects.get().reason == "other"
        assert len(mail.outbox) == 1

    def test_blocking_after_reporting_alerts_again_once(self):
        self._post(reason="spam")
        self._post(reason="blocked_user")
        self._post(reason="blocked_user")

        assert len(mail.outbox) == 2
        assert "blocked_user" in mail.outbox[1].subject

    def test_repeat_reopens_resolved_report_and_alerts_again(self):
        self._post()
        old = timezone.now() - timedelta(days=3)
        ContentReport.objects.update(status=ReportStatus.RESOLVED, created_at=old)
        Listing.objects.update(description="Edited text")

        assert self._post().status_code == 200
        report = ContentReport.objects.get()
        assert report.status == ReportStatus.OPEN
        assert report.created_at > old + timedelta(days=2)
        assert "Edited text" in report.content_snapshot
        assert len(mail.outbox) == 2

    def test_each_user_gets_their_own_report(self):
        self._post()
        self.client.force_authenticate(_user("second@test.com"))

        assert self._post().status_code == 201
        assert ContentReport.objects.count() == 2
        assert "Total reports on this item: 2" in mail.outbox[1].body

    def test_listing_without_owner_can_be_reported(self):
        Listing.objects.update(owner=None)

        assert self._post().status_code == 201
        assert "no owner" in mail.outbox[0].body

    @pytest.mark.parametrize(
        "payload",
        [
            {"target_type": "review"},
            {"reason": "nonsense"},
            {"reason": ""},
        ],
    )
    def test_invalid_values_are_rejected(self, payload):
        response = self._post(**payload)

        assert response.status_code == 400
        assert list(response.json()) == list(payload)

    @pytest.mark.parametrize(
        ("target_type", "target_id"),
        [
            ("listing", str(uuid.uuid4())),
            ("listing", "not-a-uuid"),
            ("event", "12"),
            ("tutor_profile", "999999"),
            ("tutor_profile", "9" * 30),
            ("tutor_profile", "abc"),
        ],
    )
    def test_unknown_or_malformed_target_is_404(self, target_type, target_id):
        assert self._post(target_type, target_id).status_code == 404

    def test_non_public_content_is_404(self):
        Listing.objects.update(status=ListingStatus.DRAFT)
        TutorDetail.objects.update(status=TutorStatus.PAUSED)

        assert self._post().status_code == 404
        assert self._post("event", self.event.pk).status_code == 404
        assert self._post("tutor_profile", self.tutor.pk).status_code == 404
        assert not ContentReport.objects.exists()

    def test_report_outlives_deleted_content(self):
        self._post()
        self.listing.delete()

        assert ContentReport.objects.count() == 1

    def test_switching_reasons_back_and_forth_does_not_flood_staff(self):
        for reason in ("spam", "blocked_user") * 3:
            self._post(reason=reason)

        assert len(mail.outbox) == 2
        assert ContentReport.objects.get().reason == "blocked_user"

    @pytest.mark.parametrize("path", ["/api/v1/reports/", "/api/v1/blocks/"])
    def test_requests_are_throttled(self, path, monkeypatch):
        cache.clear()
        for scope in ("report", "block"):
            monkeypatch.setitem(ScopedRateThrottle.THROTTLE_RATES, scope, "2/hour")

        statuses = [self.client.post(path, {}, "json").status_code for _ in range(3)]

        assert statuses == [400, 400, 429]
        # Reading the block list is never throttled.
        assert self.client.get("/api/v1/blocks/").status_code == 200
        cache.clear()

    def test_alert_survives_a_broker_outage(self):
        with patch(
            "apps.moderation.alerts.send_staff_alert.delay", side_effect=ConnectionError
        ):
            assert self._post().status_code == 201
        assert mail.outbox == []

        resend_unsent_staff_alerts.run()  # too recent: may still be in the queue
        assert mail.outbox == []
        StaffAlert.objects.update(created_at=timezone.now() - timedelta(minutes=6))
        resend_unsent_staff_alerts.run()
        resend_unsent_staff_alerts.run()

        assert len(mail.outbox) == 1
        assert not StaffAlert.objects.exists()

    @pytest.mark.parametrize("highlights", [5, True, None, {"a": 1}, "text"])
    def test_malformed_highlights_do_not_prevent_reports(self, highlights):
        if highlights is None:
            highlights = [None, 1]
        Listing.objects.update(highlights=highlights)

        assert self._post().status_code == 201
