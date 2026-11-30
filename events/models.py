import uuid

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


class Event(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    starts_at = models.DateTimeField()
    capacity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    is_published = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["starts_at", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(capacity__gte=1), name="event_capacity_gte_1"),
        ]

    def __str__(self) -> str:
        return self.title


class Registration(models.Model):
    class Status(models.TextChoices):
        CONFIRMED = "CONFIRMED", "Confirmed"
        CANCELLED = "CANCELLED", "Cancelled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="registrations")
    attendee_name = models.CharField(max_length=200)
    attendee_email = models.EmailField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.CONFIRMED)
    idempotency_key = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            # Backed by a unique index on (event_id, idempotency_key); also serves lookups.
            models.UniqueConstraint(
                fields=["event", "idempotency_key"],
                name="uniq_registration_idempotency_key_per_event",
            ),
            # Partial unique index: one CONFIRMED registration per email per event.
            # A CANCELLED row does not block re-registering.
            models.UniqueConstraint(
                fields=["event", "attendee_email"],
                condition=Q(status="CONFIRMED"),
                name="uniq_confirmed_registration_per_email",
            ),
        ]
        indexes = [
            # Serves the confirmed-seat count during reservation and in list annotations.
            models.Index(fields=["event", "status"], name="registration_event_status_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.attendee_email} -> {self.event_id} ({self.status})"
