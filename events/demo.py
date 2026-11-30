"""
Demo dataset and the logic that loads it.

The dataset is declarative: edit DEMO_EVENTS to change the demo. Each event
exists to show one API behaviour (see `purpose`).

Seeding is idempotent and transactional:
  - events are matched by slug and created or updated;
  - start times are relative to now, so re-running keeps the demo in the future;
  - attendees are registered through services.register_attendee() with a
    deterministic Idempotency-Key, so they obey the same capacity and
    duplicate rules as API traffic, and a re-run replays instead of duplicating;
  - everything runs in one transaction: a conflict leaves the database unchanged.

Called by the `seed_demo` management command; importable from tests.
"""

from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum

from django.db import transaction
from django.utils import timezone

from events import services
from events.models import Event, Registration


@dataclass(frozen=True)
class DemoAttendee:
    name: str
    email: str


@dataclass(frozen=True)
class DemoEvent:
    slug: str
    title: str
    capacity: int
    starts_in: timedelta
    purpose: str
    published: bool = True
    attendees: tuple[DemoAttendee, ...] = field(default_factory=tuple)


# Attendee emails deliberately differ from the README walkthrough (ada@, grace@,
# linus@), so following the walkthrough never collides with seeded data.
DEMO_EVENTS: tuple[DemoEvent, ...] = (
    DemoEvent(
        slug="django-orm-deep-dive",
        title="Django ORM Deep Dive",
        capacity=50,
        starts_in=timedelta(days=7),
        purpose="Partly booked: non-zero confirmed_count in the list.",
        attendees=(
            DemoAttendee("Margaret Hamilton", "margaret@example.com"),
            DemoAttendee("Alan Turing", "alan@example.com"),
            DemoAttendee("Katherine Johnson", "katherine@example.com"),
        ),
    ),
    DemoEvent(
        slug="async-python-in-production",
        title="Async Python in Production",
        capacity=30,
        starts_in=timedelta(days=14),
        purpose="Empty event with plenty of seats.",
    ),
    DemoEvent(
        slug="postgres-performance-clinic",
        title="PostgreSQL Performance Clinic",
        capacity=2,
        starts_in=timedelta(days=21),
        purpose="Empty, capacity 2: the README walkthrough fills it and hits 409, and runs the burst test.",
    ),
    DemoEvent(
        slug="htmx-hands-on-workshop",
        title="HTMX Hands-on Workshop",
        capacity=3,
        starts_in=timedelta(days=10),
        purpose="Sold out: seats_remaining is 0 and any new registration gets 409 event_full.",
        attendees=(
            DemoAttendee("Barbara Liskov", "barbara@example.com"),
            DemoAttendee("Dennis Ritchie", "dennis@example.com"),
            DemoAttendee("Frances Allen", "frances@example.com"),
        ),
    ),
    DemoEvent(
        slug="django-community-sprint",
        title="Django Community Sprint",
        capacity=40,
        starts_in=timedelta(days=30),
        purpose="Unpublished draft: absent from the list, 404 event_not_found by slug.",
        published=False,
    ),
)


class Action(StrEnum):
    CREATED = "created"
    UPDATED = "updated"


@dataclass(frozen=True)
class SeedResult:
    event: Event
    action: Action
    confirmed: int


def demo_slugs() -> list[str]:
    return [spec.slug for spec in DEMO_EVENTS]


def seed_key(spec: DemoEvent, attendee: DemoAttendee) -> str:
    """Deterministic Idempotency-Key: re-seeding replays rather than duplicates."""
    return f"demo-seed:{spec.slug}:{attendee.email}"


@transaction.atomic
def seed_demo_data(*, reset: bool = False) -> list[SeedResult]:
    """
    Create or update every demo event and its attendees.

    reset=True first deletes all registrations on the demo events (including
    ones made through the API during a demo), then re-seeds the attendees.
    Events outside DEMO_EVENTS are never touched.

    Raises the domain exception (EventFull, DuplicateRegistration, ...) if
    seeding conflicts with existing data; the transaction then rolls back.
    """
    if reset:
        Registration.objects.filter(event__slug__in=demo_slugs()).delete()

    now = timezone.now().replace(minute=0, second=0, microsecond=0)
    results = []
    for spec in DEMO_EVENTS:
        event, created = Event.objects.update_or_create(
            slug=spec.slug,
            defaults={
                "title": spec.title,
                "capacity": spec.capacity,
                "starts_at": now + spec.starts_in,
                # register_attendee() only accepts published events. Drafts are
                # unpublished again below, before this transaction commits, so
                # no other connection ever sees them published.
                "is_published": True,
            },
        )
        for attendee in spec.attendees:
            services.register_attendee(
                event_slug=spec.slug,
                attendee_name=attendee.name,
                attendee_email=attendee.email,
                idempotency_key=seed_key(spec, attendee),
            )
        if not spec.published:
            Event.objects.filter(pk=event.pk).update(is_published=False)
            event.is_published = False

        confirmed = event.registrations.filter(status=Registration.Status.CONFIRMED).count()
        results.append(SeedResult(event, Action.CREATED if created else Action.UPDATED, confirmed))
    return results


@transaction.atomic
def remove_demo_data() -> int:
    """Delete the demo events and their registrations. Returns the number of events removed."""
    _, by_model = Event.objects.filter(slug__in=demo_slugs()).delete()
    return by_model.get(Event._meta.label, 0)
