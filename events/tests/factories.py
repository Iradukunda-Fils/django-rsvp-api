"""
Test data builders. Plain functions with sensible defaults: each test passes
only the fields it cares about.
"""

from datetime import timedelta

from django.utils import timezone

from events.models import Event, Registration


def make_event(slug="pg-clinic", capacity=2, published=True, days=7, **fields) -> Event:
    return Event.objects.create(
        title=fields.pop("title", slug.replace("-", " ").title()),
        slug=slug,
        starts_at=fields.pop("starts_at", timezone.now() + timedelta(days=days)),
        capacity=capacity,
        is_published=published,
        **fields,
    )


def make_registration(event, email="ada@example.com", key=None, **fields) -> Registration:
    return Registration.objects.create(
        event=event,
        attendee_name=fields.pop("attendee_name", "Ada"),
        attendee_email=email,
        idempotency_key=key or f"key-{email}",
        **fields,
    )
