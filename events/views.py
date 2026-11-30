from django.http import Http404
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import generics, status
from rest_framework.exceptions import ParseError, UnsupportedMediaType
from rest_framework.response import Response
from rest_framework.views import APIView

from events import services
from events.exceptions import (
    IDEMPOTENCY_KEY_MAX_LENGTH,
    DuplicateRegistration,
    EventFull,
    EventNotFound,
    IdempotencyKeyReused,
    InvalidCursor,
    InvalidIdempotencyKey,
    MissingIdempotencyKey,
)
from events.openapi import IDEMPOTENCY_KEY_HEADER, VALIDATION_ERROR_EXAMPLE, error_example, error_response
from events.serializers import EventSerializer, RegistrationCreateSerializer, RegistrationSerializer

EVENT_NOT_FOUND_RESPONSE = error_response("No published event exists with this slug.", error_example(EventNotFound))


@extend_schema_view(
    get=extend_schema(
        operation_id="events_list",
        summary="List published events",
        description=(
            "Published events ordered by start time, with live seat availability. "
            "Cursor-paginated: follow `next` / `previous` links rather than building cursors."
        ),
        responses={
            200: EventSerializer(many=True),
            400: error_response("The `cursor` query parameter is malformed.", error_example(InvalidCursor)),
        },
    )
)
class EventListView(generics.ListAPIView):
    serializer_class = EventSerializer

    def get_queryset(self):
        return services.published_events_with_availability()


@extend_schema_view(
    get=extend_schema(
        operation_id="events_retrieve",
        summary="Retrieve a published event",
        responses={200: EventSerializer, 404: EVENT_NOT_FOUND_RESPONSE},
    )
)
class EventDetailView(generics.RetrieveAPIView):
    serializer_class = EventSerializer
    lookup_field = "slug"

    def get_queryset(self):
        return services.published_events_with_availability()

    def get_object(self):
        # Same error code as the registrations endpoint for the same condition.
        try:
            return super().get_object()
        except Http404:
            raise EventNotFound()


class EventRegistrationsView(APIView):
    """
    POST /api/v1/events/{slug}/registrations/
    201: new registration. 200: replay of an existing Idempotency-Key.
    """

    @extend_schema(
        operation_id="registrations_create",
        summary="Reserve a seat",
        description=(
            "Creates a registration (one seat) for the attendee. Safe to retry: reuse the same "
            "`Idempotency-Key` after a timeout and the original registration is returned "
            "with `200`, even if the event has filled up since. A replay is checked "
            "before capacity, so it never returns `409 event_full`.\n\n"
            "The email is normalised to lower case. Registrations are not individually "
            "addressable (there is no public read endpoint, to keep attendee emails private), "
            "so `201` carries no `Location` header; the body is the created resource."
        ),
        parameters=[IDEMPOTENCY_KEY_HEADER],
        request=RegistrationCreateSerializer,
        responses={
            201: OpenApiResponse(RegistrationSerializer, description="Registration created."),
            200: OpenApiResponse(
                RegistrationSerializer,
                description="Replay: this Idempotency-Key was already used with this email. "
                "The original registration is returned; no new seat is booked.",
            ),
            400: error_response(
                "Missing or overlong Idempotency-Key header, malformed JSON, or invalid fields.",
                error_example(MissingIdempotencyKey),
                error_example(InvalidIdempotencyKey),
                error_example(ParseError, "JSON parse error - Expecting value: line 1 column 1 (char 0)"),
                VALIDATION_ERROR_EXAMPLE,
            ),
            404: EVENT_NOT_FOUND_RESPONSE,
            409: error_response(
                "The event is full, or this email already holds a confirmed seat.",
                error_example(EventFull),
                error_example(DuplicateRegistration),
            ),
            415: error_response(
                "The request body is not `application/json`.",
                error_example(UnsupportedMediaType, 'Unsupported media type "text/plain" in request.'),
            ),
            422: error_response(
                "This Idempotency-Key was already used with a different attendee_email.",
                error_example(IdempotencyKeyReused),
            ),
        },
    )
    def post(self, request, slug):
        idempotency_key = request.headers.get("Idempotency-Key", "").strip()
        if not idempotency_key:
            raise MissingIdempotencyKey()
        if len(idempotency_key) > IDEMPOTENCY_KEY_MAX_LENGTH:
            raise InvalidIdempotencyKey()

        payload = RegistrationCreateSerializer(data=request.data)
        payload.is_valid(raise_exception=True)

        result = services.register_attendee(
            event_slug=slug,
            idempotency_key=idempotency_key,
            **payload.validated_data,
        )
        return Response(
            RegistrationSerializer(result.registration).data,
            status=status.HTTP_201_CREATED if result.created else status.HTTP_200_OK,
        )
