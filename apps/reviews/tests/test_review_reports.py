from unittest.mock import patch

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import RequestFactory
from django.urls import reverse
from knox.models import AuthToken
from rest_framework.test import APIClient

from apps.catalog.models import Listing, ListingCategory, ListingStatus
from apps.providers.models import TutorDetail
from apps.reviews.admin import ReportAdmin, ReviewAdmin
from apps.reviews.models import (
    Review,
    ReviewReport,
    TutorReview,
    TutorReviewReport,
)

User = get_user_model()


def _user(email):
    return User.objects.create_user(email=email, password="pass1234!")


@pytest.mark.django_db
class TestReviewReports:
    def setup_method(self):
        self.client = APIClient()
        self.author = _user("report-author@test.com")
        self.reporter = _user("reporter@test.com")
        self.listing = Listing.objects.create(
            title="Reported listing",
            category=ListingCategory.SCHOOLS,
            status=ListingStatus.ACTIVE,
        )
        self.review = Review.objects.create(
            listing=self.listing,
            author=self.author,
            rating=1,
            text="Inappropriate content",
        )
        self.url = reverse("v1:review-report", kwargs={"review_id": self.review.id})

    def test_authentication_is_required(self):
        response = self.client.post(self.url)

        assert response.status_code == 401

    def test_user_can_report_once_and_repeat_is_idempotent(self):
        self.client.force_authenticate(self.reporter)

        first = self.client.post(self.url)
        second = self.client.post(self.url)

        assert first.status_code == 201
        assert second.status_code == 200
        assert second.json()["report_count"] == 1
        assert ReviewReport.objects.filter(review=self.review).count() == 1

    def test_author_can_report_own_review(self):
        self.client.force_authenticate(self.author)

        response = self.client.post(self.url)

        assert response.status_code == 201
        assert ReviewReport.objects.filter(
            review=self.review,
            reporter=self.author,
        ).exists()

    def test_admin_orders_reviews_by_report_count(self):
        other_author = _user("other-author@test.com")
        priority_review = Review.objects.create(
            listing=self.listing,
            author=other_author,
            rating=2,
        )
        ReviewReport.objects.create(review=priority_review, reporter=self.reporter)
        ReviewReport.objects.create(review=priority_review, reporter=self.author)
        ReviewReport.objects.create(review=self.review, reporter=other_author)

        request = RequestFactory().get("/admin-panel/reviews/review/")
        request.user = User.objects.create_superuser(
            email="review-admin@test.com",
            password="pass1234!",
        )
        queryset = ReviewAdmin(Review, admin.site).get_queryset(request)

        assert list(queryset.values_list("id", flat=True)) == [
            priority_review.id,
            self.review.id,
        ]

    def test_deleting_review_cascades_reports(self):
        ReviewReport.objects.create(review=self.review, reporter=self.reporter)

        self.review.delete()

        assert not ReviewReport.objects.exists()

    def test_tutor_review_can_be_reported_once(self):
        tutor_user = _user("reported-tutor@test.com")
        tutor = TutorDetail.objects.create(user=tutor_user)
        tutor_review = TutorReview.objects.create(
            tutor=tutor,
            author=self.author,
            rating=1,
        )
        url = reverse(
            "v1:tutor-review-report",
            kwargs={"review_id": tutor_review.id},
        )
        self.client.force_authenticate(self.reporter)

        assert self.client.post(url).status_code == 201
        assert self.client.post(url).status_code == 200
        assert TutorReviewReport.objects.filter(review=tutor_review).count() == 1

    def test_author_can_report_own_tutor_review(self):
        tutor_user = _user("self-reported-tutor@test.com")
        tutor = TutorDetail.objects.create(user=tutor_user)
        tutor_review = TutorReview.objects.create(
            tutor=tutor,
            author=self.author,
            rating=1,
        )
        url = reverse(
            "v1:tutor-review-report",
            kwargs={"review_id": tutor_review.id},
        )
        self.client.force_authenticate(self.author)

        assert self.client.post(url).status_code == 201
        assert TutorReviewReport.objects.filter(
            review=tutor_review,
            reporter=self.author,
        ).exists()


@pytest.mark.django_db
class TestReportReasonAndAlert:
    def setup_method(self):
        self.client = APIClient()
        self.author = _user("reason-author@test.com")
        self.reporter = _user("reason-reporter@test.com")
        self.staff = User.objects.create_superuser(
            email="mod@test.com", password="pass1234!"
        )
        self.listing = Listing.objects.create(
            title="Reason listing",
            category=ListingCategory.SCHOOLS,
            status=ListingStatus.ACTIVE,
        )
        self.review = Review.objects.create(
            listing=self.listing, author=self.author, rating=1, text="Rude text"
        )
        self.url = reverse("v1:review-report", kwargs={"review_id": self.review.id})
        self.client.force_authenticate(self.reporter)

    def test_reason_is_saved_and_updated_on_repeat(
        self, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            first = self.client.post(self.url, {"reason": "spam"}, format="json")
            second = self.client.post(self.url, {"reason": "blocked_user"}, format="json")

        assert first.status_code == 201
        assert second.status_code == 200
        assert second.json() == {"detail": "Review reported.", "report_count": 1}
        assert ReviewReport.objects.get(review=self.review).reason == "blocked_user"

    def test_new_report_emails_staff_once(self, django_capture_on_commit_callbacks):
        with django_capture_on_commit_callbacks(execute=True):
            self.client.post(self.url, {"reason": "harassment"}, format="json")
            self.client.post(self.url, {"reason": "other"}, format="json")

        assert len(mail.outbox) == 1
        message = mail.outbox[0]
        assert message.to == ["mod@test.com"]
        assert "harassment" in message.subject
        for expected in (
            "Rude text",
            "reason-author@test.com",
            "reason-reporter@test.com",
            "Listing: Reason listing",
            f"/admin-panel/reviews/review/{self.review.id}/change/",
        ):
            assert expected in message.body

    def test_blocking_after_reporting_emails_staff_again_once(
        self, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            for reason in ("spam", "blocked_user", "blocked_user"):
                self.client.post(self.url, {"reason": reason}, format="json")

        assert [m.subject.rsplit(": ")[-1] for m in mail.outbox] == [
            "spam",
            "blocked_user",
        ]

    def test_switching_reasons_does_not_flood_staff(
        self, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            for reason in ("spam", "blocked_user") * 3:
                self.client.post(self.url, {"reason": reason}, format="json")

        assert len(mail.outbox) == 2

    def test_line_break_in_reason_does_not_lose_the_alert(
        self, django_capture_on_commit_callbacks
    ):
        with django_capture_on_commit_callbacks(execute=True):
            self.client.post(self.url, {"reason": "spam\nand more"}, format="json")

        assert mail.outbox[0].subject.endswith("spam and more")

    def test_tutor_review_report_saves_reason_and_alerts(
        self, django_capture_on_commit_callbacks
    ):
        tutor = TutorDetail.objects.create(user=_user("alert-tutor@test.com"))
        tutor_review = TutorReview.objects.create(
            tutor=tutor, author=self.author, rating=1
        )
        url = reverse("v1:tutor-review-report", kwargs={"review_id": tutor_review.id})

        with django_capture_on_commit_callbacks(execute=True):
            response = self.client.post(url, {"reason": "offensive"}, format="json")

        assert response.status_code == 201
        assert TutorReviewReport.objects.get(review=tutor_review).reason == "offensive"
        assert "Tutor: alert-tutor@test.com" in mail.outbox[0].body

    def test_review_with_three_reports_is_hidden_from_public_list(self):
        for i in range(3):
            ReviewReport.objects.create(
                review=self.review, reporter=_user(f"hide{i}@test.com")
            )
        url = reverse("v1:listing-reviews", kwargs={"listing_id": self.listing.id})

        response = APIClient().get(url)

        assert response.json()["count"] == 0


@pytest.mark.django_db
class TestReportModeration:
    def setup_method(self):
        self.author = _user("banned-author@test.com")
        self.reporter = _user("mod-reporter@test.com")
        listing = Listing.objects.create(
            title="Moderated listing",
            category=ListingCategory.SCHOOLS,
            status=ListingStatus.ACTIVE,
        )
        self.review = Review.objects.create(listing=listing, author=self.author, rating=1)
        self.report = ReviewReport.objects.create(
            review=self.review, reporter=self.reporter, reason="offensive"
        )
        self.request = RequestFactory().post("/admin-panel/")
        self.request.user = User.objects.create_superuser(
            email="report-admin@test.com", password="pass1234!"
        )
        self.model_admin = ReportAdmin(ReviewReport, admin.site)

    def _run(self, action):
        with patch.object(self.model_admin, "message_user"):
            getattr(self.model_admin, action)(
                self.request, ReviewReport.objects.filter(pk=self.report.pk)
            )

    def test_delete_reported_review_action(self):
        self._run("delete_reported_review")

        assert not Review.objects.filter(pk=self.review.pk).exists()
        assert not ReviewReport.objects.exists()

    def test_ban_author_blocks_login_and_existing_tokens(self):
        _, token = AuthToken.objects.create(self.author)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        assert client.get(reverse("v1:my-reviews")).status_code != 401

        self._run("ban_author")

        self.author.refresh_from_db()
        assert self.author.is_active is False
        assert client.get(reverse("v1:my-reviews")).status_code == 401
        login = APIClient().post(
            reverse("v1:users:knox_login"),
            {"email": "banned-author@test.com", "password": "pass1234!"},
            format="json",
        )
        assert login.status_code == 400

    def test_report_admin_filters_by_reason_and_date(self):
        assert self.model_admin.list_filter == ("reason", "created_at")
