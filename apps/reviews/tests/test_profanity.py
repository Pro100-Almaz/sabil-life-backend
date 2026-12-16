import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from apps.catalog.models import Listing, ListingCategory, ListingStatus
from apps.providers.models import TutorDetail
from apps.reviews.models import Review, TutorReview
from apps.reviews.profanity import contains_profanity
from apps.users.enums import UserRole

User = get_user_model()
MESSAGE = "Your review contains language that isn't allowed."


@pytest.mark.parametrize(
    "text",
    [
        "What a fucking joke",
        "total BULLSHIT",
        "этот учитель мудак",
        "Он меня заебал",
        "охуеть просто",
        "пошел нахуй",
        "сука",
        "Ёбаный сервис",
        "қотақ",
    ],
)
def test_offensive_text_is_detected(text):
    assert contains_profanity(text)


@pytest.mark.parametrize(
    "text",
    [
        "Great class, my son loved the cocktail-free assembly in Scunthorpe",
        "Dickens would be proud",
        "Отличный учитель, ребёнок доволен",
        "Небо, сукно, страхуй, победа, бляха",
        "Мұғалім өте жақсы, балам риза",
        "",
    ],
)
def test_clean_text_passes(text):
    assert not contains_profanity(text)


@pytest.mark.parametrize(
    "name",
    [
        "Shital Patel",
        "Shitij",
        "Suki Waterhouse",
        "Leonard Slutsky",
        "Uday Kotak",
        "Мудассир",
        "Ебру",
        "Ебенезер",
    ],
)
def test_real_names_pass_as_names(name):
    assert not contains_profanity(name, is_name=True)


@pytest.mark.parametrize(
    "name",
    ["Shit", "Shithead", "Slut", "Fuck You", "Мудак", "Мудила", "Ебаный", "Хуйло"],
)
def test_offensive_names_are_still_detected(name):
    assert contains_profanity(name, is_name=True)


def _user(email, role=UserRole.FAMILY):
    return User.objects.create_user(email=email, password="pass1234!", role=role)


@pytest.mark.django_db
class TestReviewTextFilter:
    def setup_method(self):
        self.client = APIClient()
        self.family = _user("clean-family@test.com")
        self.client.force_authenticate(self.family)
        self.listing = Listing.objects.create(
            title="Clean listing",
            category=ListingCategory.SCHOOLS,
            status=ListingStatus.ACTIVE,
        )
        self.tutor = TutorDetail.objects.create(
            user=_user("clean-tutor@test.com", UserRole.TUTOR)
        )

    def test_listing_review_create_rejects_profanity(self):
        url = reverse("v1:listing-reviews", kwargs={"listing_id": self.listing.id})

        response = self.client.post(url, {"rating": 1, "text": "shit school"})

        assert response.status_code == 400
        assert response.json()["text"] == [MESSAGE]
        assert not Review.objects.exists()

    def test_listing_review_update_rejects_profanity(self):
        review = Review.objects.create(listing=self.listing, author=self.family, rating=3)
        url = reverse("v1:review-detail", kwargs={"review_id": review.id})

        response = self.client.patch(url, {"text": "пиздец"})

        assert response.status_code == 400
        assert response.json()["text"] == [MESSAGE]

    def test_tutor_review_create_rejects_profanity(self):
        url = reverse("v1:tutor-reviews", kwargs={"tutor_id": self.tutor.id})

        response = self.client.post(url, {"rating": 1, "text": "bitch"})

        assert response.status_code == 400
        assert response.json()["text"] == [MESSAGE]

    def test_tutor_review_update_rejects_profanity(self):
        review = TutorReview.objects.create(
            tutor=self.tutor, author=self.family, rating=3
        )
        url = reverse("v1:tutor-review-detail", kwargs={"review_id": review.id})

        response = self.client.patch(url, {"text": "you cunt"})

        assert response.status_code == 400
        assert response.json()["text"] == [MESSAGE]
