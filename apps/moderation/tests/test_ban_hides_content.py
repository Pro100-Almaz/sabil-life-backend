from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.catalog.models import (
    Event,
    Listing,
    ListingCategory,
    ListingClient,
    ListingStatus,
)
from apps.inquiries.models import Inquiry, InquiryStatus
from apps.providers.models import (
    ListingOwnershipRequest,
    StatusChoices,
    TutorDetail,
    TutorStatus,
)
from apps.providers.services import OwnershipReviewError, review_ownership_request
from apps.subscriptions.models import MasterclassSubscription
from apps.users.models import Role, UserRole
from apps.users.utils import ban_user

User = get_user_model()


def _user(email, role):
    user = User.objects.create_user(email=email, password="pass1234!")
    user.roles.add(Role.objects.get_or_create(name=role)[0])
    return user


@pytest.mark.django_db
class TestBanHidesContent:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.owner = _user("owner@test.com", UserRole.TUTOR)
        self.listing = self._listing("Owned", self.owner)
        # Must stay public whatever happens to the first owner.
        self.others = [
            self._listing("Ownerless", None),
            self._listing("Other", _user("other@test.com", UserRole.MASTERCLASS)),
        ]
        self.tutor = TutorDetail.objects.create(user=self.owner)
        self.client = APIClient()

    def _listing(self, title, owner):
        listing = Listing.objects.create(
            title=title,
            category=ListingCategory.MASTERCLASSES,
            status=ListingStatus.ACTIVE,
            owner=owner,
        )
        Event.objects.create(
            listing=listing, title=title, starts_at=timezone.now() + timedelta(days=1)
        )
        return listing

    def _detail_urls(self):
        listing_args = [self.listing.pk]
        return [
            reverse("v1:catalog:listings-detail", args=listing_args),
            reverse("v1:catalog:listing-events", args=listing_args),
            reverse("v1:listing-reviews", args=listing_args),
            reverse("v1:catalog:events-detail", args=[self.listing.events.get().pk]),
            reverse("v1:catalog:tutors-detail", args=[self.tutor.pk]),
            reverse("v1:tutor-reviews", args=[self.tutor.pk]),
        ]

    def _counts(self):
        def count(name):
            return self.client.get(reverse(f"v1:catalog:{name}")).json()["count"]

        categories = self.client.get(reverse("v1:catalog:categories")).json()
        masterclasses = next(c for c in categories if c["key"] == "MASTERCLASSES")
        return (
            count("listings-list"),
            count("events-list"),
            count("tutors-list"),
            masterclasses["count"],
        )

    def _statuses(self):
        return {self.client.get(url).status_code for url in self._detail_urls()}

    def test_ban_hides_everything_and_unban_restores_it(self):
        assert self._counts() == (3, 3, 1, 3)
        assert self._statuses() == {200}

        ban_user(self.owner)

        assert self._counts() == (2, 2, 0, 2)
        assert self._statuses() == {404}
        listings = self.client.get(reverse("v1:catalog:listings-list")).json()
        assert {row["title"] for row in listings["results"]} == {"Ownerless", "Other"}

        self.owner.is_active = True
        self.owner.save()

        assert self._counts() == (3, 3, 1, 3)
        assert self._statuses() == {200}

    def test_listings_of_self_deleted_accounts_stay_public(self):
        User.objects.filter(pk=self.owner.pk).update(
            is_active=False, deleted_at=timezone.now()
        )

        assert self._counts()[0] == 3

    def test_families_cannot_engage_with_a_banned_owners_listing(self):
        ban_user(self.owner)
        self.client.force_authenticate(_user("family@test.com", UserRole.FAMILY))

        enroll = self.client.post(
            reverse("v1:catalog:listing-enrollment-list"), {"listing": self.listing.pk}
        )
        subscribe = self.client.post(
            "/api/v1/subscriptions/", {"listing_id": self.listing.pk}
        )
        review = self.client.post(
            reverse("v1:listing-reviews", args=[self.listing.pk]), {"rating": 5}
        )
        report = self.client.post(
            reverse("v1:content-report"),
            {"target_type": "listing", "target_id": self.listing.pk, "reason": "spam"},
        )

        assert (enroll.status_code, subscribe.status_code) == (400, 400)
        assert (review.status_code, report.status_code) == (404, 404)
        assert not ListingClient.objects.exists()
        assert not MasterclassSubscription.objects.exists()

    def test_banning_a_closed_account_hides_its_listings(self):
        User.objects.filter(pk=self.owner.pk).update(
            is_active=False, deleted_at=timezone.now()
        )
        self.owner.refresh_from_db()

        ban_user(self.owner)

        assert self.owner.is_banned
        assert self._counts()[0] == 2

    def test_closing_an_account_after_a_lifted_ban_keeps_listings_public(self):
        ban_user(self.owner)
        self.owner.is_active = True
        self.owner.save()
        self.client.force_authenticate(self.owner)

        response = self.client.delete(
            reverse("v1:users:delete-me"), {"password": "pass1234!"}
        )

        assert response.status_code == 204
        self.owner.refresh_from_db()
        assert not self.owner.is_banned
        self.client.force_authenticate(None)
        assert self._counts()[0] == 3

    @pytest.mark.parametrize("hidden_by", ["ban", "removal"])
    def test_hidden_tutors_cannot_be_reviewed(self, hidden_by):
        family = _user("family@test.com", UserRole.FAMILY)
        Inquiry.objects.create(
            family=family, tutor=self.tutor, message="Hi", status=InquiryStatus.ACCEPTED
        )
        if hidden_by == "ban":
            ban_user(self.owner)
        else:
            TutorDetail.objects.update(status=TutorStatus.DELETED)
        self.client.force_authenticate(family)
        url = reverse("v1:tutor-reviews", args=[self.tutor.pk])

        assert self.client.get(url).status_code == 404
        assert self.client.post(url, {"rating": 5}).status_code == 404

    def test_ban_rejects_pending_ownership_requests(self):
        request = ListingOwnershipRequest.objects.create(
            user=self.owner, listing=self.others[0]
        )

        ban_user(self.owner)

        request.refresh_from_db()
        assert request.status == StatusChoices.REJECTED

    def test_inactive_users_cannot_be_given_a_listing(self):
        User.objects.filter(pk=self.owner.pk).update(is_active=False)
        request = ListingOwnershipRequest.objects.create(
            user=self.owner, listing=self.others[0]
        )

        with pytest.raises(OwnershipReviewError):
            review_ownership_request(request.pk, StatusChoices.APPROVED)

        self.others[0].refresh_from_db()
        assert self.others[0].owner is None
