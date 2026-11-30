"""
Business logic for events and registrations.

Views handle HTTP; this module owns queries, locking, and domain rules so they
can be called from views, management commands, or tests alike.
"""

from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q, QuerySet

from events.exceptions import (
    DuplicateRegistration,
    EventFull,
    EventNotFound,
    IdempotencyKeyReused,
)
from events.models import Event, Registration

CONFIRMED = Registration.Status.CONFIRMED


def published_events_with_availability() -> QuerySet[Event]:
    """Published events annotated with seat counts, computed in the same SQL query."""
    return (
        Event.objects.filter(is_published=True)
        .annotate(confirmed_count=Count("registrations", filter=Q(registrations__status=CONFIRMED)))
        .annotate(seats_remaining=F("capacity") - F("confirmed_count"))
    )


@dataclass(frozen=True)
class RegistrationResult:
    registration: Registration
    created: bool


def register_attendee(
    *,
    event_slug: str,
    attendee_name: str,
    attendee_email: str,
    idempotency_key: str,
) -> RegistrationResult:
    """
    Reserve one seat. Safe under concurrent requests and client retries.

    The event row is locked with SELECT ... FOR UPDATE, so all reservations for
    one event run one at a time: the idempotency lookup, the capacity count and
    the insert all see a consistent state. Reservations for different events
    do not block each other.
    """
    email = attendee_email.strip().lower()

    with transaction.atomic():
        try:
            event = Event.objects.select_for_update().get(slug=event_slug, is_published=True)
        except Event.DoesNotExist:
            raise EventNotFound()

        # Replay: checked before capacity, so a retry succeeds even once the event is full.
        existing = (
            Registration.objects.select_related("event")
            .filter(event=event, idempotency_key=idempotency_key)
            .first()
        )
        if existing is not None:
            if existing.attendee_email != email:
                raise IdempotencyKeyReused()
            return RegistrationResult(existing, created=False)

        if Registration.objects.filter(event=event, attendee_email=email, status=CONFIRMED).exists():
            raise DuplicateRegistration()

        confirmed = Registration.objects.filter(event=event, status=CONFIRMED).count()
        if confirmed >= event.capacity:
            raise EventFull()

        try:
            # Savepoint: an IntegrityError here must not poison the outer transaction.
            with transaction.atomic():
                registration = Registration.objects.create(
                    event=event,
                    attendee_name=attendee_name.strip(),
                    attendee_email=email,
                    idempotency_key=idempotency_key,
                )
        except IntegrityError:
            # Unreachable while the row lock is held; the DB constraints are the backstop.
            raise DuplicateRegistration()

    return RegistrationResult(registration, created=True)
