from datetime import timedelta

import pytest
from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.catalog.models import Event, Listing, ListingCategory, ListingStatus
from apps.inquiries.models import Inquiry
from apps.moderation.models import ContentReport, ReportStatus, UserBlock
from apps.notifications.models import Notification
from apps.notifications.tasks import notify_inquiry_result, notify_provider_event
from apps.providers.models import ProviderFollow, TutorDetail
from apps.reviews.models import Review, TutorReview
from apps.users.models import Role, UserRole

User = get_user_model()
BLOCKS = "/api/v1/blocks/"


def _user(email, role=UserRole.FAMILY, **extra):
    user = User.objects.create_user(email=email, password="pass1234!", **extra)
    user.roles.add(Role.objects.get_or_create(name=role)[0])
    return user


def _client(user=None):
    client = APIClient()
    if user:
        client.force_authenticate(user)
    return client


@pytest.mark.django_db
class TestUserBlocks:
    @pytest.fixture(autouse=True)
    def _setup(self, django_capture_on_commit_callbacks):
        self.capture = django_capture_on_commit_callbacks
        self.admin = User.objects.create_superuser(
            email="mod@test.com", password="pass1234!"
        )
        self.family = _user("family@test.com")
        self.provider = _user("bad@test.com", UserRole.TUTOR, full_name="Bad Provider")
        self.other = _user("other@test.com", UserRole.TUTOR)
        self.listing = self._listing("Blocked listing", self.provider)
        self.other_listing = self._listing("Other listing", self.other)
        self._listing("Ownerless listing", None)
        self.tutor = TutorDetail.objects.create(user=self.provider, bio="Rude bio")
        self.other_tutor = TutorDetail.objects.create(user=self.other)
        # The blocked person also reviews other people's content.
        self.review = Review.objects.create(
            listing=self.other_listing, author=self.provider, rating=1, text="Rude text"
        )
        Review.objects.create(listing=self.other_listing, author=self.admin, rating=5)
        TutorReview.objects.create(tutor=self.other_tutor, author=self.provider, rating=1)
        self.client = _client(self.family)

    def _listing(self, title, owner):
        listing = Listing.objects.create(
            title=title,
            category=ListingCategory.SCHOOLS,
            status=ListingStatus.ACTIVE,
            owner=owner,
        )
        Event.objects.create(
            listing=listing, title=title, starts_at=timezone.now() + timedelta(days=1)
        )
        return listing

    def _block(self, user=None, **context):
        with self.capture(execute=True):
            return self.client.post(
                BLOCKS, {"user_id": (user or self.provider).uuid, **context}, "json"
            )

    def _visible(self, client):
        """Everything the blocked person contributes to, as seen by `client`."""

        def get(path):
            return client.get(f"/api/v1/{path}")

        categories = get("categories/").json()
        detail = get(f"listings/{self.other_listing.pk}/").json()
        return {
            "listings": get("listings/").json()["count"],
            "events": get("events/").json()["count"],
            "tutors": get("tutors/").json()["count"],
            "schools": next(c["count"] for c in categories if c["key"] == "SCHOOLS"),
            "embedded reviews": len(detail["reviews"]),
            "reviews": get(f"listings/{self.other_listing.pk}/reviews/").json()["count"],
            "tutor reviews": get(f"tutors/{self.other_tutor.pk}/reviews/").json()[
                "count"
            ],
            "details": {
                get(path).status_code
                for path in (
                    f"listings/{self.listing.pk}/",
                    f"listings/{self.listing.pk}/events/",
                    f"listings/{self.listing.pk}/reviews/",
                    f"events/{self.listing.events.get().pk}/",
                    f"tutors/{self.tutor.pk}/",
                    f"tutors/{self.tutor.pk}/reviews/",
                )
            },
        }

    def test_block_hides_everything_for_the_blocker_only_until_unblocked(self):
        everything = {
            "listings": 3,
            "events": 3,
            "tutors": 2,
            "schools": 3,
            "embedded reviews": 2,
            "reviews": 2,
            "tutor reviews": 1,
            "details": {200},
        }
        assert self._visible(self.client) == everything

        assert self._block().status_code == 201

        assert self._visible(self.client) == {
            "listings": 2,
            "events": 2,
            "tutors": 1,
            "schools": 2,
            "embedded reviews": 1,
            "reviews": 1,
            "tutor reviews": 0,
            "details": {404},
        }
        assert self._visible(_client()) == everything
        assert self._visible(_client(_user("second@test.com"))) == everything

        url = f"{BLOCKS}{self.provider.uuid}/"
        assert self.client.delete(url).status_code == 204
        assert self._visible(self.client) == everything
        assert self.client.delete(url).status_code == 204

    def test_list_shows_only_own_blocks(self):
        response = self._block()
        UserBlock.objects.create(blocker=self.other, blocked=self.family)

        rows = self.client.get(BLOCKS).json()["results"]

        assert rows == [response.json()]
        assert rows[0]["user_id"] == str(self.provider.uuid)
        assert rows[0]["name"] == "Bad Provider"
        assert set(rows[0]) == {"user_id", "name", "created_at"}

    def test_cannot_remove_someone_elses_block(self):
        UserBlock.objects.create(blocker=self.other, blocked=self.provider)

        self.client.delete(f"{BLOCKS}{self.provider.uuid}/")

        assert UserBlock.objects.count() == 1

    @pytest.mark.parametrize(
        ("target_type", "text"),
        [
            ("listing", "Title: Blocked listing"),
            ("event", "Listing: Blocked listing"),
            ("tutor_profile", "Rude bio"),
            ("review", "Rude text"),
            ("tutor_review", "Rating: 1"),
        ],
    )
    def test_staff_are_alerted_with_the_content(self, target_type, text):
        target = {
            "listing": self.listing,
            "event": self.listing.events.get(),
            "tutor_profile": self.tutor,
            "review": self.review,
            "tutor_review": TutorReview.objects.get(),
        }[target_type]

        self._block(target_type=target_type, target_id=str(target.pk))

        report = ContentReport.objects.get()
        assert (report.target_type, report.reason) == ("user", "blocked_user")
        assert report.target_id == str(self.provider.uuid)
        assert (report.owner, report.reporter) == (self.provider, self.family)
        assert text in report.content_snapshot
        (message,) = mail.outbox
        assert message.to == ["mod@test.com"]
        assert text in message.body
        assert "Bad Provider <bad@test.com>" in message.body
        user_admin = reverse("admin:users_customuser_change", args=[self.provider.pk])
        assert user_admin in message.body

    @pytest.mark.parametrize("target_id", [None, "nonsense", "other"])
    def test_bad_context_never_stops_a_block(self, target_id):
        if target_id == "other":  # exists, but isn't the blocked user's
            target_id = str(self.other_listing.pk)
        context = {"target_id": target_id} if target_id else {}

        for target_type in ("listing", "review"):
            UserBlock.objects.all().delete()
            response = self._block(target_type=target_type, **context)
            assert response.status_code == 201

        assert ContentReport.objects.get().content_snapshot == "Name: Bad Provider"

    def test_repeat_and_reblock_do_not_spam_staff(self):
        self._block()
        assert self._block().status_code == 200
        UserBlock.objects.all().delete()
        assert self._block().status_code == 201

        assert UserBlock.objects.count() == 1
        assert len(mail.outbox) == 1

    def test_block_removes_only_the_blockers_follow(self):
        for client in (self.family, self.other):
            ProviderFollow.objects.create(client=client, provider=self.provider)

        self._block()

        assert ProviderFollow.objects.get().client == self.other

    def test_invalid_requests(self):
        unknown = self.client.post(
            BLOCKS, {"user_id": "00000000-0000-4000-8000-000000000000"}, "json"
        )

        assert self._block(self.family).status_code == 400
        assert self.client.post(BLOCKS, {}, "json").status_code == 400
        assert unknown.status_code == 404
        assert _client().get(BLOCKS).status_code == 401
        assert _client().post(BLOCKS, {}, "json").status_code == 401
        assert not UserBlock.objects.exists()

    def test_users_cannot_be_reported_directly(self):
        response = self.client.post(
            "/api/v1/reports/",
            {"target_type": "user", "target_id": self.provider.uuid, "reason": "spam"},
            "json",
        )

        assert response.status_code == 400

    def test_tutor_list_exposes_the_id_needed_to_block(self):
        rows = self.client.get("/api/v1/tutors/").json()["results"]

        assert str(self.provider.uuid) in {row["user_id"] for row in rows}

    def test_admin_queue_handles_user_reports(self, rf, monkeypatch):
        self._block()
        model_admin = site.get_model_admin(ContentReport)
        sent = []
        monkeypatch.setattr(model_admin, "message_user", lambda r, m, lvl: sent.append(m))
        request = rf.post("/")
        request.user = self.admin
        queryset = ContentReport.objects.all()

        model_admin.remove_content(request, queryset)
        assert sent[0].startswith("Skipped") and len(sent) == 1
        assert queryset.get().status == ReportStatus.OPEN
        assert "admin-panel/users/customuser" in model_admin.item(queryset.get())

        model_admin.ban_owner(request, queryset)
        self.provider.refresh_from_db()
        assert self.provider.is_active is False

    def test_blocked_provider_cannot_be_followed_again(self):
        self._block()

        response = self.client.post(
            "/api/v1/provider-subscriptions/", {"provider_id": self.provider.uuid}, "json"
        )

        assert response.status_code == 404
        assert not ProviderFollow.objects.exists()

    def test_event_notifications_skip_followers_who_blocked_the_provider(self):
        for client in (self.family, self.other):
            ProviderFollow.objects.create(client=client, provider=self.provider)
        UserBlock.objects.create(blocker=self.family, blocked=self.provider)
        event = Event.objects.create(
            listing=self.listing,
            title="New",
            starts_at=timezone.now() + timedelta(days=1),
        )

        notify_provider_event.run(str(event.pk), self.provider.pk)

        assert Notification.objects.get(event=event).user == self.other

    @pytest.mark.parametrize("blocker", ["tutor", "family"])
    def test_no_new_inquiries_after_a_block(self, blocker):
        pair = [self.provider, self.family]
        if blocker == "family":
            pair.reverse()
        UserBlock.objects.create(blocker=pair[0], blocked=pair[1])

        response = self.client.post(
            "/api/v1/inquiries/", {"tutor_id": self.tutor.pk, "message": "Hi"}, "json"
        )

        assert response.status_code == 400
        assert response.json() == {"detail": "This tutor is no longer available."}
        assert not Inquiry.objects.exists()

    def test_tutor_no_longer_sees_or_hears_from_a_blocked_family(self):
        blocked = Inquiry.objects.create(
            family=self.family, tutor=self.tutor, message="Rude"
        )
        kept = Inquiry.objects.create(
            family=_user("nice@test.com"), tutor=self.tutor, message="Hello"
        )
        UserBlock.objects.create(blocker=self.provider, blocked=self.family)
        client = _client(self.provider)
        url = "/api/v1/tutor/inquiries/"

        rows = client.get(url).json()["results"]
        notify_inquiry_result.run(str(blocked.pk))

        assert [row["id"] for row in rows] == [str(kept.pk)]
        assert client.get(f"{url}{blocked.pk}/").status_code == 404
        assert not Notification.objects.filter(user=self.provider).exists()
