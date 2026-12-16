import logging

from django.db.models import Count, QuerySet
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import filters, mixins, permissions, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response

from apps.catalog.filters import ListingFilter, TutorFilter
from apps.catalog.models import (
    Event,
    Listing,
    ListingCategory,
    ListingClient,
    ListingClientStatus,
    ListingTag,
    ListingTagGroup,
)
from apps.catalog.schema import (
    CATEGORIES_SCHEMA,
    LISTING_DETAIL_SCHEMA,
    LISTING_LIST_PARAMETERS,
    LISTING_LIST_SCHEMA,
)
from apps.catalog.serializers import (
    CategoryCountSerializer,
    EventSerializer,
    ListingCardSerializer,
    ListingClientListSerializer,
    ListingClientOwnerSerializer,
    ListingClientSerializer,
    ListingDetailSerializer,
    ListingTagGroupSerializer,
    TutorCardSerializer,
)
from apps.catalog.services import (
    annotate_distance_km,
    draft_expired_one_time_masterclasses,
    get_driving_distance_km,
)
from apps.moderation.blocks import exclude_blocked
from apps.providers.models import TutorDetail, TutorStatus, TutorSubject
from apps.users.enums import UserRole
from apps.users.permissions import IsFamily, IsMasterclass

logger = logging.getLogger(__name__)


@extend_schema_view(
    list=extend_schema(
        summary="List active listings",
        parameters=LISTING_LIST_PARAMETERS,
        responses=LISTING_LIST_SCHEMA,
    ),
    retrieve=extend_schema(
        summary="Retrieve listing detail",
        responses=LISTING_DETAIL_SCHEMA,
    ),
)
class ListingViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Public read-only ViewSet for Listing.

    list:   GET /api/v1/listings/
    detail: GET /api/v1/listings/{id}/

    Only public listings are returned (ACTIVE, owner not banned).  Distance
    annotation (haversine) is added when the caller supplies valid lat + lng
    query params.  Sort order is controlled by the ?sort= param; the default
    Meta ordering applies when sort is absent or unrecognised.
    """

    permission_classes = [permissions.AllowAny]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_class = ListingFilter
    lookup_field = "id"
    # Allow DRF OrderingFilter on explicit model fields if needed in future;
    # the custom ?sort= logic below takes precedence.
    ordering_fields = ["rating", "price_from_qar", "created_at"]

    def list(self, request: Request, *args, **kwargs) -> Response:
        draft_expired_one_time_masterclasses()
        return super().list(request, *args, **kwargs)

    def retrieve(self, request: Request, *args, **kwargs) -> Response:
        instance = self.get_object()

        lat_str = request.query_params.get("lat")
        lng_str = request.query_params.get("lng")
        if (
            lat_str is not None
            and lng_str is not None
            and instance.lat is not None
            and instance.lng is not None
        ):
            try:
                lat, lng = float(lat_str), float(lng_str)
                instance.driving_distance_km = get_driving_distance_km(
                    lat, lng, instance.lat, instance.lng
                )
            except TypeError, ValueError:
                instance.driving_distance_km = None

        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    def get_queryset(self) -> QuerySet:
        qs = (
            exclude_blocked(Listing.objects.public(), self.request.user, "owner")
            .prefetch_related("images")
            .prefetch_related("tags")
        )
        if self.action == "retrieve":
            qs = qs.prefetch_related("contacts", "events")
        if self.request.user.is_authenticated:
            qs = qs.exclude(owner=self.request.user)

        # ------------------------------------------------------------------
        # Distance annotation
        # ------------------------------------------------------------------
        lat_str = self.request.query_params.get("lat")
        lng_str = self.request.query_params.get("lng")
        lat: float | None = None
        lng: float | None = None

        if lat_str is not None and lng_str is not None:
            try:
                lat = float(lat_str)
                lng = float(lng_str)
                qs = annotate_distance_km(qs, lat, lng)
            except TypeError, ValueError:
                logger.debug(
                    "Invalid lat/lng params (%s, %s) — distance not annotated.",
                    lat_str,
                    lng_str,
                )

        # ------------------------------------------------------------------
        # Max-distance radius filter (only meaningful after annotation)
        # ------------------------------------------------------------------
        max_dist_str = self.request.query_params.get("max_distance_km")
        if max_dist_str is not None and lat is not None:
            try:
                max_dist = float(max_dist_str)
                qs = qs.filter(distance_km__lte=max_dist)
            except TypeError, ValueError:
                pass

        # ------------------------------------------------------------------
        # Sort
        # ------------------------------------------------------------------
        sort = self.request.query_params.get("sort")
        if sort == "distance":
            if lat is not None:
                # NULLs last: listings without coordinates sort to the bottom
                qs = qs.order_by("distance_km", "-is_featured")
            else:
                # lat/lng absent — silently fall back to default ordering
                logger.debug("?sort=distance requested without lat/lng — ignored.")
        elif sort == "rating":
            qs = qs.order_by("-rating", "-review_count")
        elif sort == "price_low":
            qs = qs.order_by("price_from_qar")
        # Default: model Meta ordering (-is_featured, -created_at) applies.

        return qs

    def get_serializer_class(self):
        if self.action == "retrieve":
            return ListingDetailSerializer
        return ListingCardSerializer


@extend_schema(
    summary="List all categories with ACTIVE listing counts",
    responses=CATEGORIES_SCHEMA,
)
@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def categories_view(request: Request) -> Response:
    """
    GET /api/v1/categories/

    Returns all ListingCategory choices, each with the count of ACTIVE listings.
    Zero-count categories are always included so the frontend can render empty tabs.
    """
    # Aggregate counts for ACTIVE listings only
    counts: dict[str, int] = dict(
        exclude_blocked(Listing.objects.public(), request.user, "owner")
        .values_list("category")
        .annotate(cnt=Count("id"))
        .values_list("category", "cnt")
    )

    data = [
        {"key": key, "count": counts.get(key, 0)}
        for key, _label in ListingCategory.choices
    ]

    serializer = CategoryCountSerializer(data, many=True)
    return Response(serializer.data)


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def listing_tags_view(request: Request) -> Response:
    """
    GET /api/v1/tags/?category=CATEGORY
    Returns all of the tags belonging to this category
    """
    qs = ListingTag.objects.all()
    category = request.query_params.get("category")
    if category:
        qs = qs.filter(category=category.upper())

    names = list(qs.values_list("name", flat=True))
    return Response(names)


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def listing_tags_group_view(request: Request) -> Response:
    """
    GET /api/v1/tag-groups/?category=CATEGORY
    :return: list of all nested tag groups belonging to this category
    """
    qs = ListingTagGroup.objects.prefetch_related("tags").all()
    category = request.query_params.get("category")
    if category:
        qs = qs.filter(category=category.upper())

    serializer = ListingTagGroupSerializer(qs, many=True)
    return Response(serializer.data)


class TutorListViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [permissions.AllowAny]
    serializer_class = TutorCardSerializer

    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_class = TutorFilter

    ordering_fields = ["rating", "price_per_hour_qar", "created_at", "years_experience"]

    def get_queryset(self):
        qs = (
            TutorDetail.objects.select_related("user")
            .select_related("avatar")
            .filter(
                user__roles__name=UserRole.TUTOR,
                user__is_active=True,
                deleted_at__isnull=True,
                status=TutorStatus.ACTIVE,
            )
            .order_by("-rating", "-review_count")
        )
        if self.request.user.is_authenticated:
            qs = qs.exclude(user=self.request.user)

        return exclude_blocked(qs, self.request.user, "user")


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def tutor_subjects_view(request: Request) -> Response:
    names = list(TutorSubject.objects.values_list("name", flat=True))
    return Response(names)


@extend_schema_view(
    list=extend_schema(
        summary="List the caller's listing requests (client / FAMILY)",
        description=(
            "Returns the listings the authenticated family user has requested, "
            "each embedding the full listing card alongside the request status."
        ),
    ),
    create=extend_schema(
        summary="Request a listing (client / FAMILY)",
        description=(
            "Creates a ListingClient linking the authenticated family user to a "
            "listing. The status is auto-set to ACCEPTED for now (the PENDING "
            "approval flow is reserved for tutor Inquiries)."
        ),
    ),
    destroy=extend_schema(
        summary="Cancel a listing request (client / FAMILY)",
        description="Deletes the caller's own ListingClient by its id.",
    ),
)
class ListingClientViewSet(
    mixins.ListModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    Client-side endpoints for FAMILY users to request / list / cancel a listing.

    list:    GET    /api/v1/listing-enrollment/
    create:  POST   /api/v1/listing-enrollment/
    destroy: DELETE /api/v1/listing-enrollment/{id}/

    The queryset is scoped to the caller, so a user only ever sees / deletes
    their own requests.
    """

    permission_classes = [IsFamily]
    lookup_field = "id"

    def get_serializer_class(self):
        if self.action == "list":
            return ListingClientListSerializer
        return ListingClientSerializer

    def get_queryset(self) -> QuerySet:
        return ListingClient.objects.select_related("listing").filter(
            user=self.request.user
        )

    def perform_create(self, serializer):
        # Auto-accept for now; the PENDING → ACCEPTED/REJECTED owner flow is
        # wired up below for future use.
        serializer.save(
            user=self.request.user,
            status=ListingClientStatus.ACCEPTED,
        )


@extend_schema_view(
    list=extend_schema(
        summary="List clients who requested an owned listing (owner / MASTERCLASS)",
        description=(
            "Returns the ListingClient records for listings owned by the "
            "authenticated provider, including each client's user info and the "
            "request status. Filter to a single listing with ?listing={uuid}."
        ),
    ),
    partial_update=extend_schema(
        summary="Change a client request status (owner / MASTERCLASS)",
        description="PATCH the status of a request (ACCEPTED / REJECTED / PENDING).",
    ),
)
class ListingOwnerViewSet(
    mixins.ListModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """
    Owner-side endpoints for MASTERCLASS providers to manage requests on the
    listings they own.

    list:           GET   /api/v1/listing-clients/
    partial_update: PATCH /api/v1/listing-clients/{id}/

    Ownership is enforced by scoping the queryset to listings owned by the
    caller, so a provider can only see / modify requests on their own listings.
    """

    permission_classes = [IsMasterclass]
    serializer_class = ListingClientOwnerSerializer
    lookup_field = "id"
    http_method_names = ["get", "patch", "head", "options"]

    def get_queryset(self) -> QuerySet:
        qs = ListingClient.objects.select_related("user", "listing").filter(
            listing__owner=self.request.user
        )
        listing_id = self.request.query_params.get("listing")
        if listing_id:
            qs = qs.filter(listing_id=listing_id)
        return qs


class EventViewSet(viewsets.ReadOnlyModelViewSet):
    """Public events, limited to events on public listings.

    Events on draft/pending/rejected/expired listings, and on listings of banned
    owners, are hidden, matching the
    public listing endpoints. The nested route 404s for unknown/non-public listings.
    """

    permission_classes = [permissions.AllowAny]
    serializer_class = EventSerializer
    queryset = Event.objects.all()  # narrowed to public listings below

    def get_queryset(self):
        listings = exclude_blocked(Listing.objects.public(), self.request.user, "owner")
        qs = super().get_queryset().filter(listing__in=listings)
        listing_id = self.kwargs.get("listing_id")
        if listing_id is not None:
            get_object_or_404(listings, id=listing_id)
            qs = qs.filter(listing_id=listing_id)
        return qs
