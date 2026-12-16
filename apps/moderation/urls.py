from django.urls import path

from apps.moderation.views import ContentReportView

urlpatterns = [
    path("reports/", ContentReportView.as_view(), name="content-report"),
]
