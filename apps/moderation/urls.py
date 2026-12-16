from django.urls import path

from apps.moderation.views import (
    ContentReportView,
    UserBlockDeleteView,
    UserBlockListCreateView,
)

urlpatterns = [
    path("reports/", ContentReportView.as_view(), name="content-report"),
    path("blocks/", UserBlockListCreateView.as_view(), name="user-blocks"),
    path("blocks/<uuid:user_id>/", UserBlockDeleteView.as_view(), name="user-unblock"),
]
