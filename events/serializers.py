from rest_framework import serializers

from events.models import Event, Registration


class EventSerializer(serializers.ModelSerializer):
    # Output only: events are created by operators, not through the API.

    # Provided by services.published_events_with_availability() annotations.
    confirmed_count = serializers.IntegerField(read_only=True)
    seats_remaining = serializers.IntegerField(read_only=True)

    class Meta:
        model = Event
        fields = ["id", "title", "slug", "starts_at", "capacity", "confirmed_count", "seats_remaining"]
        read_only_fields = fields


def _max_length(field_name: str) -> int:
    return Registration._meta.get_field(field_name).max_length


class RegistrationCreateSerializer(serializers.Serializer):
    # Limits come from the model columns. EmailValidator alone allows 320
    # characters, which would overflow varchar(254) and fail at the database.
    attendee_name = serializers.CharField(max_length=_max_length("attendee_name"))
    attendee_email = serializers.EmailField(max_length=_max_length("attendee_email"))


class RegistrationSerializer(serializers.ModelSerializer):
    # Output only: input is validated by RegistrationCreateSerializer.
    event = serializers.SlugRelatedField(slug_field="slug", read_only=True, help_text="Slug of the event.")

    class Meta:
        model = Registration
        fields = ["id", "event", "attendee_name", "attendee_email", "status", "created_at"]
        read_only_fields = fields
