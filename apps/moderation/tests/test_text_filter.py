from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from apps.catalog.models import Event, Listing, ListingCategory, ListingStatus
from apps.moderation.validators import PROFANITY_MESSAGE
from apps.providers.models import ListingOwnershipRequest, TutorDetail
from apps.users.models import Role, UserRole

User = get_user_model()
API = "/api/v1"


@pytest.mark.django_db
class TestProviderTextFilter:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.user = User.objects.create_user(
            email="provider@test.com", password="pass1234!", full_name="Old Name"
        )
        for name in (UserRole.MASTERCLASS, UserRole.TUTOR):
            self.user.roles.add(Role.objects.get_or_create(name=name)[0])
        self.listing = Listing.objects.create(
            title="Pottery",
            category=ListingCategory.MASTERCLASSES,
            status=ListingStatus.ACTIVE,
            owner=self.user,
        )
        self.listing_url = f"{API}/provider/listings/{self.listing.pk}/"
        self.tutor_url = f"{API}/provider/tutor-detail/"
        TutorDetail.objects.create(user=self.user)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _patch(self, url, **data):
        return self.client.patch(url, data, format="json")

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("title", "Shit class"),
            ("subtitle", "fucking great"),
            ("description", "Отличный курс\nпиздец"),
            ("highlights", ["Small groups", "no bitches"]),
            ("neighborhood", "shithole"),
        ],
    )
    def test_listing_fields(self, field, value):
        response = self._patch(self.listing_url, **{field: value})

        assert response.status_code == 400
        assert response.json() == {field: [PROFANITY_MESSAGE]}
        self.listing.refresh_from_db()
        assert self.listing.title == "Pottery"
        assert self.listing.status == ListingStatus.ACTIVE

    def test_listing_contact_label(self):
        contact = {"contact_type": "EMAIL", "value": "a@test.com", "label": "bitch"}

        response = self._patch(self.listing_url, contacts=[contact])

        assert response.status_code == 400
        assert response.json()["contacts"][0] == {"label": [PROFANITY_MESSAGE]}

    def test_listing_create(self):
        response = self.client.post(
            f"{API}/provider/listings/",
            {
                "title": "Fuck this",
                "category": "MASTERCLASSES",
                "neighborhood": "Lusail",
                "starts_at": timezone.now() + timedelta(days=1),
            },
            format="json",
        )

        assert response.status_code == 400
        assert response.json() == {"title": [PROFANITY_MESSAGE]}
        assert Listing.objects.count() == 1

    @pytest.mark.parametrize("field", ["title", "description", "location"])
    def test_event_fields(self, field):
        url = f"{self.listing_url}events/"
        payload = {"title": "Open day", "starts_at": timezone.now() + timedelta(days=1)}

        rejected = self.client.post(url, payload | {field: "shit"}, format="json")
        accepted = self.client.post(url, payload, format="json")

        assert rejected.status_code == 400
        assert rejected.json() == {field: [PROFANITY_MESSAGE]}
        assert accepted.status_code == 201
        assert Event.objects.count() == 1

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("display_name", "Fuck You"),
            ("bio", "сука"),
            ("credentials", "PhD in bullshit"),
            ("subjects", ["Maths", "shit"]),
            ("availability", "whenever, bitch"),
            ("city", "Shitville"),
        ],
    )
    def test_tutor_fields(self, field, value):
        response = self._patch(self.tutor_url, **{field: value})

        assert response.status_code == 400
        assert response.json() == {field: [PROFANITY_MESSAGE]}

    def test_real_names_are_allowed_as_names_only(self):
        assert self._patch(self.tutor_url, display_name="Li Hui").status_code == 200
        self.user.refresh_from_db()
        assert self.user.full_name == "Li Hui"
        assert self._patch(self.tutor_url, bio="dick").status_code == 400

    def test_clean_text_is_saved_and_length_limit_still_applies(self):
        ok = self._patch(
            self.listing_url, title="Glass", highlights=["Kids welcome"], subtitle=""
        )
        too_long = self._patch(self.listing_url, title="a" * 201)

        assert ok.status_code == 200
        assert too_long.status_code == 400
        assert "200" in too_long.json()["title"][0]

    def test_ownership_request_message(self):
        school = Listing.objects.create(
            title="School",
            category=ListingCategory.SCHOOLS,
            status=ListingStatus.ACTIVE,
        )

        response = self.client.post(
            f"{API}/provider/ownership-requests/",
            {"listing_id": school.pk, "message": "give it to me, bitch"},
            format="json",
        )

        assert response.status_code == 400
        assert response.json() == {"message": [PROFANITY_MESSAGE]}
        assert not ListingOwnershipRequest.objects.exists()

    def test_account_names(self):
        register = APIClient().post(
            f"{API}/auth/register/",
            {"email": "n@test.com", "password": "Str0ng-pass!", "full_name": "Shithead"},
            format="json",
        )
        edit = self.client.post(
            f"{API}/auth/edit-profile/", {"new_name": "Cunt"}, format="json"
        )

        assert (register.status_code, edit.status_code) == (400, 400)
        assert register.json() == {"full_name": [PROFANITY_MESSAGE]}
        assert edit.json() == {"new_name": [PROFANITY_MESSAGE]}

    @pytest.mark.parametrize("value", [5, True, "text", {"a": "b"}, ["ok", 5]])
    def test_highlights_must_be_a_list_of_strings(self, value):
        response = self._patch(self.listing_url, highlights=value)

        assert response.status_code == 400
        assert response.json() == {"highlights": ["Must be a list of strings."]}
