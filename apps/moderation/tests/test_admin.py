from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from knox.models import AuthToken
from rest_framework.test import APIClient

from apps.catalog.models import Event, Listing, ListingCategory, ListingStatus
from apps.moderation.models import ContentReport, ReportStatus
from apps.moderation.services import reports_path, submit_report
from apps.notifications.models import Notification
from apps.providers.models import TutorDetail, TutorStatus
from apps.users.models import Role, UserRole

User = get_user_model()


def _user(email, **extra):
    return User.objects.create_user(email=email, password="pass1234!", **extra)


@pytest.mark.django_db
class TestContentReportAdmin:
    @pytest.fixture(autouse=True)
    def _setup(self, django_capture_on_commit_callbacks, settings):
        # Admin pages link static files; tests run without collectstatic.
        settings.STORAGES = {
            **settings.STORAGES,
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
        self.capture = django_capture_on_commit_callbacks
        self.url = reverse("admin:moderation_contentreport_changelist")
        self.owner = _user("owner@test.com")
        self.owner.roles.add(Role.objects.get_or_create(name=UserRole.TUTOR)[0])
        self.reporters = [_user("r1@test.com"), _user("r2@test.com")]
        self.listing = Listing.objects.create(
            title="Art studio",
            category=ListingCategory.MASTERCLASSES,
            status=ListingStatus.ACTIVE,
            owner=self.owner,
        )
        self.event = Event.objects.create(
            listing=self.listing,
            title="Open day",
            starts_at=timezone.now() + timedelta(days=1),
        )
        self.tutor = TutorDetail.objects.create(user=self.owner, bio="Tutor bio")
        self.admin = User.objects.create_superuser(
            email="mod@test.com", password="pass1234!"
        )
        self.client = Client()
        self.client.force_login(self.admin)

    def _report(self, target_type, target, reporter=0):
        return submit_report(
            reporter=self.reporters[reporter],
            target_type=target_type,
            target=target,
            reason="spam",
        )[0]

    def _run(self, action, *reports):
        with self.capture(execute=True):
            response = self.client.post(
                self.url,
                {"action": action, "_selected_action": [r.pk for r in reports]},
                follow=True,
            )
        assert response.status_code == 200
        return [str(m) for m in response.context["messages"]]

    def _open(self):
        return ContentReport.objects.filter(status=ReportStatus.OPEN).count()

    def test_remove_listing_hides_it_notifies_owner_and_resolves_all_reports(self):
        first = self._report("listing", self.listing)
        self._report("listing", self.listing, reporter=1)
        other = self._report("event", self.event)

        assert self._run("remove_content", first) == ["Removed 1 item(s)."]

        self.listing.refresh_from_db()
        assert self.listing.status == ListingStatus.REJECTED
        assert "user report" in self.listing.comment
        detail = reverse("v1:catalog:listings-detail", args=[self.listing.pk])
        assert APIClient().get(detail).status_code == 404
        assert Notification.objects.filter(user=self.owner).count() == 1
        assert list(ContentReport.objects.filter(status="OPEN")) == [other]

    def test_same_item_selected_twice_is_removed_once(self):
        reports = [self._report("listing", self.listing, reporter=i) for i in (0, 1)]

        assert self._run("remove_content", *reports) == ["Removed 1 item(s)."]
        assert Notification.objects.filter(user=self.owner).count() == 1

    def test_removed_event_is_deleted_and_owner_can_still_be_banned(self):
        report = self._report("event", self.event)

        self._run("remove_content", report)
        assert not Event.objects.exists()
        assert self._open() == 0

        self._run("ban_owner", report)
        self.owner.refresh_from_db()
        assert self.owner.is_active is False

    def test_already_deleted_item_just_resolves_the_report(self):
        report = self._report("event", self.event)
        self.event.delete()

        (message,) = self._run("remove_content", report)

        assert "already removed" in message
        assert self._open() == 0

    def test_tutor_cannot_restore_a_removed_profile(self):
        report = self._report("tutor_profile", self.tutor)
        tutors = reverse("v1:catalog:tutors-list")
        assert APIClient().get(tutors).json()["count"] == 1

        self._run("remove_content", report)

        assert APIClient().get(tutors).json()["count"] == 0
        client = APIClient()
        client.force_authenticate(self.owner)
        url = "/api/v1/provider/tutor-detail/"
        restore = client.patch(url, {"status": "ACTIVE"}, format="json")
        assert restore.status_code == 400
        assert "moderators" in restore.json()["status"][0]
        # Fixing the text is fine, but does not bring the profile back.
        assert client.patch(url, {"bio": "Fixed"}, format="json").status_code == 200
        self.tutor.refresh_from_db()
        assert self.tutor.status == TutorStatus.DELETED

    def test_tutor_can_still_pause_and_resume(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        for status in ("PAUSED", "ACTIVE"):
            response = client.patch(
                "/api/v1/provider/tutor-detail/", {"status": status}, format="json"
            )
            assert response.status_code == 200

    def test_ban_owner_ends_sessions(self):
        report = self._report("listing", self.listing)
        AuthToken.objects.create(self.owner)

        assert self._run("ban_owner", report) == ["Banned 1 owner(s)."]

        self.owner.refresh_from_db()
        assert self.owner.is_active is False
        assert not AuthToken.objects.filter(user=self.owner).exists()

    def test_ban_skips_staff_and_ownerless_content(self):
        Listing.objects.update(owner=self.admin)
        self.listing.refresh_from_db()
        staff_report = self._report("listing", self.listing)
        Listing.objects.update(owner=None)
        self.listing.refresh_from_db()
        ownerless = self._report("listing", self.listing, reporter=1)

        (message,) = self._run("ban_owner", staff_report, ownerless)

        assert message.startswith("Skipped")
        self.admin.refresh_from_db()
        assert self.admin.is_active is True

    def test_mark_resolved_leaves_content_public(self):
        self._run("mark_resolved", self._report("listing", self.listing))

        assert self._open() == 0
        self.listing.refresh_from_db()
        assert self.listing.status == ListingStatus.ACTIVE

    def test_queue_filters_and_order(self):
        old = self._report("listing", self.listing)
        ContentReport.objects.update(created_at=timezone.now() - timedelta(hours=25))
        new = self._report("event", self.event)
        resolved = self._report("tutor_profile", self.tutor)
        ContentReport.objects.filter(pk=resolved.pk).update(status="RESOLVED")

        def rows(**params):
            response = self.client.get(self.url, params)
            assert response.status_code == 200
            return list(response.context["cl"].result_list)

        assert rows() == [old, new, resolved]
        assert rows(age="overdue") == [old]
        assert rows(age="new") == [new, resolved]
        assert rows(target_type__exact="event") == [new]
        assert rows(status__exact="RESOLVED") == [resolved]
        assert rows(reason__exact="other") == []
        assert rows(q=str(self.listing.pk)) == [old]

    @pytest.mark.parametrize("deleted", [False, True])
    def test_detail_page_shows_snapshot(self, deleted):
        report = self._report("event", self.event)
        if deleted:
            self.event.delete()

        page = self.client.get(
            reverse("admin:moderation_contentreport_change", args=[report.pk])
        ).content.decode()

        assert "Title: Open day" in page
        listing_link = reverse("admin:catalog_listing_change", args=[self.listing.pk])
        assert (listing_link in page) is not deleted

    def test_view_only_staff_get_no_moderation_actions(self):
        viewer = _user("viewer@test.com", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_contentreport"))
        self.client.force_login(viewer)
        report = self._report("listing", self.listing)

        for action in ("remove_content", "ban_owner", "mark_resolved"):
            self._run(action, report)

        self.listing.refresh_from_db()
        self.owner.refresh_from_db()
        assert self.listing.status == ListingStatus.ACTIVE
        assert self.owner.is_active is True
        assert self._open() == 1

    def test_email_link_lists_only_reports_on_that_item(self):
        report = self._report("tutor_profile", self.tutor)
        # A search for the tutor's short id would match this one too.
        Listing.objects.update(description=f"Room {self.tutor.pk}")
        self.listing.refresh_from_db()
        self._report("listing", self.listing)

        response = self.client.get(reports_path(report))

        assert response.status_code == 200
        assert list(response.context["cl"].result_list) == [report]

    @pytest.mark.parametrize("delete_profile_first", [False, True])
    def test_removed_tutor_cannot_start_over(self, delete_profile_first):
        self._run("remove_content", self._report("tutor_profile", self.tutor))
        client = APIClient()
        client.force_authenticate(self.owner)
        profile = "/api/v1/provider/tutor-detail/"
        client.patch(profile, {"bio": "Same again"}, format="json")
        if delete_profile_first:
            assert client.delete(profile).status_code == 204

        cancel = client.delete("/api/v1/provider/verify/TUTOR/")
        create = client.post(profile, {"bio": "Same again"}, format="json")

        assert cancel.status_code == 400
        assert "moderators" in cancel.json()["detail"]
        assert create.status_code == (400 if delete_profile_first else 409)
        self.tutor.refresh_from_db()
        assert self.tutor.is_removed

    def test_tutor_who_deleted_their_own_profile_can_start_over(self):
        client = APIClient()
        client.force_authenticate(self.owner)
        profile = "/api/v1/provider/tutor-detail/"
        client.patch(profile, {"bio": "Edited"}, format="json")
        client.delete(profile)

        cancel = client.delete("/api/v1/provider/verify/TUTOR/")
        create = client.post(profile, {"bio": "New"}, format="json")

        assert (cancel.status_code, create.status_code) == (204, 201)
