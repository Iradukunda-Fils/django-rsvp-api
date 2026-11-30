"""
POST /api/v1/events/{slug}/registrations/: behaviour and error contract.

Every response is also validated against the OpenAPI schema by
APIContractTestCase, so these tests double as contract tests.
"""

from django.test import SimpleTestCase
from django.urls import reverse

from events.exceptions import IDEMPOTENCY_KEY_MAX_LENGTH
from events.models import Registration
from events.tests.factories import make_event
from meetuppass.testing.openapi import APIContractTestCase


class RegistrationAPITests(APIContractTestCase):
    def setUp(self):
        self.event = make_event(capacity=2)
        self.url = reverse("event-registrations", args=[self.event.slug])
        self.detail_url = reverse("event-detail", args=[self.event.slug])

    def register(self, email="ada@example.com", key="key-1", name="Ada"):
        return self.client.post(
            self.url,
            {"attendee_name": name, "attendee_email": email},
            content_type="application/json",
            headers={"Idempotency-Key": key},
        )

    def assertError(self, response, status_code, code):
        self.assertEqual(response.status_code, status_code)
        self.assertEqual(response.json()["error"]["code"], code)

    # Success paths

    def test_successful_registration_decrements_seats_remaining(self):
        self.assertEqual(self.client.get(self.detail_url).json()["seats_remaining"], 2)

        response = self.register()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "CONFIRMED")
        self.assertEqual(response.json()["event"], self.event.slug)
        body = self.client.get(self.detail_url).json()
        self.assertEqual(body["confirmed_count"], 1)
        self.assertEqual(body["seats_remaining"], 1)

    def test_email_is_normalised_to_lower_case(self):
        response = self.register(email="Ada@Example.COM")
        self.assertEqual(response.json()["attendee_email"], "ada@example.com")

    # Idempotency

    def test_replayed_idempotency_key_returns_200_without_duplicate(self):
        first = self.register(key="retry-key")
        self.register(email="b@example.com", key="key-b")  # event is now full

        replay = self.register(key="retry-key")

        self.assertEqual(first.status_code, 201)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json(), first.json())
        self.assertEqual(Registration.objects.filter(idempotency_key="retry-key").count(), 1)

    def test_idempotency_key_whitespace_is_ignored(self):
        first = self.register(key="key-1")
        replay = self.register(key="  key-1  ")
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json()["id"], first.json()["id"])

    def test_reused_key_with_different_email_returns_422(self):
        self.register(key="key-1")
        self.assertError(self.register(email="grace@example.com", key="key-1"), 422, "idempotency_key_reused")

    def test_missing_idempotency_key_returns_400(self):
        response = self.client.post(
            self.url, {"attendee_name": "Ada", "attendee_email": "ada@example.com"}, content_type="application/json"
        )
        self.assertError(response, 400, "missing_idempotency_key")

    def test_blank_idempotency_key_counts_as_missing(self):
        self.assertError(self.register(key="   "), 400, "missing_idempotency_key")

    def test_idempotency_key_length_boundary(self):
        self.assertEqual(self.register(key="k" * IDEMPOTENCY_KEY_MAX_LENGTH).status_code, 201)
        self.assertError(self.register(key="k" * (IDEMPOTENCY_KEY_MAX_LENGTH + 1)), 400, "invalid_idempotency_key")

    # Domain rules

    def test_full_event_returns_409(self):
        self.register(email="a@example.com", key="key-a")
        self.register(email="b@example.com", key="key-b")

        response = self.register(email="c@example.com", key="key-c")

        self.assertError(response, 409, "event_full")
        self.assertEqual(Registration.objects.filter(event=self.event).count(), 2)

    def test_duplicate_email_returns_409(self):
        self.register(key="key-1")
        self.assertError(self.register(email="ADA@example.com", key="key-2"), 409, "duplicate_registration")

    def test_unpublished_event_returns_404(self):
        hidden = make_event(slug="hidden", published=False)
        response = self.client.post(
            reverse("event-registrations", args=[hidden.slug]),
            {"attendee_name": "Ada", "attendee_email": "ada@example.com"},
            content_type="application/json",
            headers={"Idempotency-Key": "k"},
        )
        self.assertError(response, 404, "event_not_found")

    # Input validation

    def test_invalid_payload_returns_400_with_details(self):
        response = self.register(email="not-an-email")
        self.assertError(response, 400, "validation_error")
        self.assertIn("attendee_email", response.json()["error"]["details"])

    def test_missing_fields_are_reported_per_field(self):
        response = self.client.post(self.url, {}, content_type="application/json", headers={"Idempotency-Key": "k"})
        self.assertError(response, 400, "validation_error")
        self.assertEqual(set(response.json()["error"]["details"]), {"attendee_name", "attendee_email"})

    def test_email_longer_than_column_is_rejected_before_the_database(self):
        # EmailValidator accepts up to 320 characters; the column holds 254.
        # Without the serializer limit PostgreSQL raises DataError (500).
        too_long = "a" * 245 + "@example.io"  # 256 characters
        response = self.register(email=too_long)
        self.assertError(response, 400, "validation_error")
        self.assertIn("attendee_email", response.json()["error"]["details"])
        self.assertFalse(Registration.objects.exists())

    def test_non_object_body_returns_validation_error(self):
        response = self.client.post(self.url, "[]", content_type="application/json", headers={"Idempotency-Key": "k"})
        self.assertError(response, 400, "validation_error")
        self.assertIn("non_field_errors", response.json()["error"]["details"])

    def test_malformed_json_returns_parse_error(self):
        response = self.client.post(self.url, "{bad", content_type="application/json", headers={"Idempotency-Key": "k"})
        self.assertError(response, 400, "parse_error")

    def test_non_json_body_returns_415(self):
        response = self.client.post(self.url, "hello", content_type="text/plain", headers={"Idempotency-Key": "k"})
        self.assertError(response, 415, "unsupported_media_type")


class InputLimitsMatchModelTests(SimpleTestCase):
    """Validation limits must equal the database columns they protect."""

    def test_idempotency_key_limit_matches_column(self):
        self.assertEqual(IDEMPOTENCY_KEY_MAX_LENGTH, Registration._meta.get_field("idempotency_key").max_length)

    def test_serializer_limits_match_columns(self):
        from events.serializers import RegistrationCreateSerializer

        fields = RegistrationCreateSerializer().fields
        for name in ("attendee_name", "attendee_email"):
            with self.subTest(field=name):
                self.assertEqual(fields[name].max_length, Registration._meta.get_field(name).max_length)
