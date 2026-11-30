"""
Demo data: the dataset (events/demo.py) and `manage.py seed_demo`.

  DemoDatasetTests          invariants of the declarative dataset, no database
  SeedDemoCommandTests      the command via call_command(): idempotency, reset,
                            remove, isolation, production guard, rollback
  SeededDataThroughAPITests the seeded states, observed through the real API
                            (every response is contract-checked)
"""

import re
from datetime import timedelta
from io import StringIO

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.core.validators import validate_slug
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from events import services
from events.demo import DEMO_EVENTS, demo_slugs
from events.models import Event, Registration
from events.tests.factories import make_event, make_registration
from meetuppass.testing.openapi import APIContractTestCase

SPECS = {spec.slug: spec for spec in DEMO_EVENTS}


def seed(*args) -> str:
    out = StringIO()
    call_command("seed_demo", *args, stdout=out, stderr=StringIO())
    return out.getvalue()


class DemoDatasetTests(SimpleTestCase):
    def test_slugs_are_unique_and_valid(self):
        self.assertEqual(len(demo_slugs()), len(set(demo_slugs())))
        for slug in demo_slugs():
            with self.subTest(slug=slug):
                try:
                    validate_slug(slug)
                except ValidationError:
                    self.fail(f"invalid slug {slug!r}")

    def test_attendees_fit_capacity_and_are_unique(self):
        for spec in DEMO_EVENTS:
            with self.subTest(event=spec.slug):
                emails = [a.email for a in spec.attendees]
                self.assertLessEqual(len(emails), spec.capacity)
                self.assertEqual(len(emails), len(set(emails)))
                self.assertEqual(emails, [e.lower() for e in emails], "store emails normalised")

    def test_every_event_starts_in_the_future(self):
        for spec in DEMO_EVENTS:
            with self.subTest(event=spec.slug):
                self.assertGreater(spec.starts_in.total_seconds(), 0)

    def test_covers_every_state_the_demo_needs(self):
        self.assertTrue(any(not s.published for s in DEMO_EVENTS), "a draft, for 404")
        self.assertTrue(any(len(s.attendees) == s.capacity for s in DEMO_EVENTS if s.published), "a sold-out event")
        clinic = SPECS["postgres-performance-clinic"]  # used by the README walkthrough
        self.assertEqual((clinic.capacity, clinic.attendees, clinic.published), (2, (), True))

    def test_seeded_emails_do_not_collide_with_readme_walkthrough(self):
        readme = settings.BASE_DIR / "README.md"
        if not readme.exists():  # excluded from the Docker image
            self.skipTest("README.md not available")
        walkthrough = set(re.findall(r"[\w.+-]+@example\.com", readme.read_text()))
        seeded = {a.email for spec in DEMO_EVENTS for a in spec.attendees}
        self.assertTrue(walkthrough, "README walkthrough emails not found")
        self.assertFalse(walkthrough & seeded)


class SeedDemoCommandTests(TestCase):
    def demo_state(self):
        return {
            e.slug: (e.title, e.capacity, e.is_published, e.registrations.filter(status="CONFIRMED").count())
            for e in Event.objects.filter(slug__in=demo_slugs())
        }

    def expected_state(self):
        return {s.slug: (s.title, s.capacity, s.published, len(s.attendees)) for s in DEMO_EVENTS}

    def test_creates_every_event_in_its_declared_state(self):
        output = seed()

        self.assertEqual(self.demo_state(), self.expected_state())
        self.assertEqual(output.count("created"), len(DEMO_EVENTS))
        self.assertIn("demo data ready", output)

    def test_is_idempotent(self):
        seed()
        ids = dict(Event.objects.values_list("slug", "id"))
        registrations = set(Registration.objects.values_list("id", flat=True))

        output = seed()

        self.assertEqual(dict(Event.objects.values_list("slug", "id")), ids)
        self.assertEqual(set(Registration.objects.values_list("id", flat=True)), registrations)
        self.assertEqual(output.count("updated"), len(DEMO_EVENTS))

    def test_rerun_restores_edited_events_and_moves_dates_forward(self):
        seed()
        Event.objects.filter(slug__in=demo_slugs()).update(
            title="edited", capacity=999, is_published=False, starts_at=timezone.now() - timedelta(days=1)
        )

        seed()

        self.assertEqual(self.demo_state(), self.expected_state())
        self.assertFalse(Event.objects.filter(slug__in=demo_slugs(), starts_at__lte=timezone.now()).exists())

    def test_rerun_keeps_registrations_made_during_the_demo(self):
        seed()
        services.register_attendee(
            event_slug="postgres-performance-clinic",
            attendee_name="Ada",
            attendee_email="ada@example.com",
            idempotency_key="demo-run",
        )

        seed()

        self.assertEqual(Registration.objects.filter(event__slug="postgres-performance-clinic").count(), 1)

    def test_reset_clears_demo_registrations_and_reseeds_attendees(self):
        seed()
        clinic = Event.objects.get(slug="postgres-performance-clinic")
        make_registration(clinic, email="ada@example.com", key="demo-run")

        output = seed("--reset")

        self.assertEqual(self.demo_state(), self.expected_state())
        self.assertIn("demo registrations reset", output)

    def test_remove_deletes_demo_events_and_their_registrations(self):
        seed()

        output = seed("--remove")

        self.assertFalse(Event.objects.filter(slug__in=demo_slugs()).exists())
        self.assertFalse(Registration.objects.filter(event__slug__in=demo_slugs()).exists())
        self.assertIn(f"removed {len(DEMO_EVENTS)} demo event(s)", output)

    def test_never_touches_events_outside_the_dataset(self):
        mine = make_event(slug="my-own-meetup", capacity=5)
        make_registration(mine)

        for args in ((), ("--reset",), ("--remove",)):
            with self.subTest(args=args):
                seed(*args)
                mine.refresh_from_db()
                self.assertEqual(mine.registrations.count(), 1)

    def test_reset_and_remove_are_mutually_exclusive(self):
        with self.assertRaisesMessage(CommandError, "not allowed with argument"):
            seed("--reset", "--remove")

    @override_settings(DEMO_DATA_ENABLED=False)
    def test_refused_when_demo_data_is_disabled(self):
        for args in ((), ("--reset",), ("--remove",)):
            with self.subTest(args=args), self.assertRaisesMessage(CommandError, "DJANGO_DEMO_DATA=1"):
                seed(*args)
        self.assertFalse(Event.objects.exists())

    def test_conflict_rolls_back_everything(self):
        # An API user already registered a seeded attendee's email with another key.
        existing = make_event(slug="django-orm-deep-dive", title="Before", capacity=50)
        make_registration(existing, email="margaret@example.com", key="api-key")

        with self.assertRaisesMessage(CommandError, "duplicate_registration"):
            seed()

        existing.refresh_from_db()
        self.assertEqual(existing.title, "Before", "the update was rolled back")
        self.assertEqual(Event.objects.filter(slug__in=demo_slugs()).count(), 1, "no other event was created")

    def test_reset_resolves_a_conflict(self):
        existing = make_event(slug="django-orm-deep-dive", capacity=50)
        make_registration(existing, email="margaret@example.com", key="api-key")

        seed("--reset")

        self.assertEqual(self.demo_state(), self.expected_state())


class SeededDataThroughAPITests(APIContractTestCase):
    @classmethod
    def setUpTestData(cls):
        seed()

    def register(self, slug, email, key):
        return self.client.post(
            reverse("event-registrations", args=[slug]),
            {"attendee_name": "Demo", "attendee_email": email},
            content_type="application/json",
            headers={"Idempotency-Key": key},
        )

    def test_list_shows_published_events_with_live_counts(self):
        results = {e["slug"]: e for e in self.client.get(reverse("event-list")).json()["results"]}

        self.assertEqual(set(results), {s.slug for s in DEMO_EVENTS if s.published})
        for slug, event in results.items():
            with self.subTest(event=slug):
                self.assertEqual(event["confirmed_count"], len(SPECS[slug].attendees))
                self.assertEqual(event["seats_remaining"], SPECS[slug].capacity - len(SPECS[slug].attendees))

    def test_draft_is_hidden(self):
        response = self.client.get(reverse("event-detail", args=["django-community-sprint"]))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "event_not_found")

    def test_sold_out_event_rejects_new_registrations(self):
        response = self.register("htmx-hands-on-workshop", "new@example.com", "k1")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "event_full")

    def test_readme_walkthrough_on_the_clinic(self):
        statuses = [
            self.register("postgres-performance-clinic", "ada@example.com", "demo-key-1").status_code,
            self.register("postgres-performance-clinic", "ada@example.com", "demo-key-1").status_code,
            self.register("postgres-performance-clinic", "grace@example.com", "demo-key-2").status_code,
            self.register("postgres-performance-clinic", "linus@example.com", "demo-key-3").status_code,
        ]
        self.assertEqual(statuses, [201, 200, 201, 409])
