"""
manage.py seed_demo: load, reset, or remove the demo dataset (events/demo.py).

    python manage.py seed_demo            create or update demo events and attendees
    python manage.py seed_demo --reset    also delete registrations made during a demo
    python manage.py seed_demo --remove   delete the demo events entirely

Refused unless settings.DEMO_DATA_ENABLED (on in development, or with DJANGO_DEMO_DATA=1).
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from rest_framework.exceptions import APIException

from events.demo import DEMO_EVENTS, remove_demo_data, seed_demo_data


class Command(BaseCommand):
    help = "Create or update the demo events and attendees. Safe to run repeatedly."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--reset",
            action="store_true",
            help="Delete every registration on the demo events, then re-seed the demo attendees.",
        )
        mode.add_argument(
            "--remove",
            action="store_true",
            help="Delete the demo events and their registrations.",
        )

    def handle(self, *args, reset: bool, remove: bool, **options):
        if not settings.DEMO_DATA_ENABLED:
            raise CommandError(
                "Demo data is disabled because DEBUG is off. It creates public, published events. "
                "Set DJANGO_DEMO_DATA=1 to allow it in this environment."
            )

        if remove:
            removed = remove_demo_data()
            self.stdout.write(self.style.SUCCESS(f"removed {removed} demo event(s)"))
            return

        try:
            results = seed_demo_data(reset=reset)
        except APIException as exc:
            # A domain rule rejected a seeded attendee (e.g. the email was
            # already registered through the API). Nothing was written.
            raise CommandError(
                f"Seeding conflicts with existing data ({exc.get_codes()}: {exc.detail}). "
                "Nothing was changed. Run with --reset to clear demo registrations first."
            ) from exc

        width = max(len(spec.slug) for spec in DEMO_EVENTS)
        for result in results:
            event = result.event
            visibility = "published" if event.is_published else "draft"
            self.stdout.write(
                f"{result.action:<8} {event.slug:<{width}}  "
                f"{result.confirmed:>3}/{event.capacity:<3} seats taken  {visibility}"
            )
        if reset:
            self.stdout.write("demo registrations reset")
        self.stdout.write(self.style.SUCCESS("demo data ready"))
