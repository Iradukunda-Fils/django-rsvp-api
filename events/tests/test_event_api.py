"""
GET /api/v1/events/ and /api/v1/events/{slug}/: queries, filtering, pagination.

Every response is also validated against the OpenAPI schema by APIContractTestCase.
"""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from events.models import Event, Registration
from events.pagination import EventCursorPagination
from events.tests.factories import make_event, make_registration
from meetuppass.testing.openapi import APIContractTestCase


class EventListQueryTests(APIContractTestCase):
    def add_events(self, count, registrations_each):
        for i in range(count):
            event = make_event(slug=f"event-{Event.objects.count()}", capacity=10, days=i + 1)
            for j in range(registrations_each):
                make_registration(event, email=f"dev{j}@example.com", key=f"k-{j}", attendee_name=f"Dev {j}")

    def test_list_runs_in_constant_number_of_queries(self):
        url = reverse("event-list")

        self.add_events(count=1, registrations_each=1)
        with self.assertNumQueries(1):
            small = self.client.get(url)

        self.add_events(count=15, registrations_each=4)
        with self.assertNumQueries(1):
            large = self.client.get(url)

        self.assertEqual(len(small.json()["results"]), 1)
        results = large.json()["results"]
        self.assertEqual(len(results), 16)
        self.assertEqual(results[-1]["confirmed_count"], 4)
        self.assertEqual(results[-1]["seats_remaining"], 6)

    def test_list_excludes_unpublished_and_cancelled(self):
        event = make_event(slug="visible", capacity=5)
        make_event(slug="draft", published=False)
        make_registration(event, status=Registration.Status.CANCELLED)

        results = self.client.get(reverse("event-list")).json()["results"]

        self.assertEqual([e["slug"] for e in results], ["visible"])
        self.assertEqual(results[0]["seats_remaining"], 5)

    def test_list_is_ordered_by_start_time(self):
        make_event(slug="later", days=9)
        make_event(slug="sooner", days=1)
        results = self.client.get(reverse("event-list")).json()["results"]
        self.assertEqual([e["slug"] for e in results], ["sooner", "later"])

    def test_page_envelope_always_has_next_and_previous(self):
        self.add_events(count=1, registrations_each=0)
        body = self.client.get(reverse("event-list")).json()
        self.assertIsNone(body["next"])
        self.assertIsNone(body["previous"])

    def test_following_next_link_walks_every_event_once(self):
        self.add_events(count=5, registrations_each=0)
        seen, url = [], reverse("event-list") + "?page_size=2"
        while url:
            body = self.client.get(url).json()
            seen += [e["slug"] for e in body["results"]]
            url = body["next"]
        self.assertEqual(sorted(seen), sorted(Event.objects.values_list("slug", flat=True)))
        self.assertEqual(len(seen), len(set(seen)))

    def test_malformed_cursor_returns_400(self):
        response = self.client.get(reverse("event-list"), {"cursor": "garbage"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "invalid_cursor")


class PageSizeTests(APIContractTestCase):
    """The page_size rules stated in the schema's parameter description."""

    @classmethod
    def setUpTestData(cls):
        start = timezone.now()
        Event.objects.bulk_create(
            Event(title=f"E{i}", slug=f"e-{i}", starts_at=start + timedelta(hours=i), capacity=1, is_published=True)
            for i in range(EventCursorPagination.max_page_size + 5)
        )

    def page_length(self, **params):
        return len(self.client.get(reverse("event-list"), params).json()["results"])

    def test_default_page_size(self):
        self.assertEqual(self.page_length(), EventCursorPagination.page_size)

    def test_requested_page_size(self):
        self.assertEqual(self.page_length(page_size=7), 7)

    def test_page_size_is_capped(self):
        self.assertEqual(self.page_length(page_size=1000), EventCursorPagination.max_page_size)

    def test_invalid_page_size_uses_default(self):
        for value in ("0", "-3", "abc"):
            with self.subTest(page_size=value):
                self.assertEqual(self.page_length(page_size=value), EventCursorPagination.page_size)


class EventDetailTests(APIContractTestCase):
    def test_returns_published_event(self):
        event = make_event(slug="clinic", capacity=3)
        make_registration(event)

        body = self.client.get(reverse("event-detail", args=["clinic"])).json()

        self.assertEqual(body["slug"], "clinic")
        self.assertEqual((body["confirmed_count"], body["seats_remaining"]), (1, 2))

    def test_unpublished_event_returns_event_not_found(self):
        make_event(slug="draft", published=False)
        response = self.client.get(reverse("event-detail", args=["draft"]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "event_not_found")

    def test_unknown_slug_returns_event_not_found(self):
        response = self.client.get(reverse("event-detail", args=["no-such-event"]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "event_not_found")
