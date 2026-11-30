"""Overbooking protection under real concurrency. Requires PostgreSQL."""

import threading
import unittest

from django.db import close_old_connections, connection
from django.test import TransactionTestCase, tag

from events import services
from events.exceptions import EventFull
from events.models import Registration
from events.tests.factories import make_event


@tag("postgres", "slow")
@unittest.skipUnless(connection.vendor == "postgresql", "row locking requires PostgreSQL")
class ConcurrentReservationTests(TransactionTestCase):
    """Real threads, real connections: proves select_for_update() prevents overbooking."""

    def test_concurrent_requests_never_exceed_capacity(self):
        event = make_event(capacity=2)
        attempts = 10
        barrier = threading.Barrier(attempts)
        outcomes = []

        def attempt(i):
            barrier.wait()
            try:
                services.register_attendee(
                    event_slug=event.slug,
                    attendee_name=f"Dev {i}",
                    attendee_email=f"dev{i}@example.com",
                    idempotency_key=f"key-{i}",
                )
                outcomes.append("created")
            except EventFull:
                outcomes.append("full")
            finally:
                close_old_connections()
                connection.close()

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(attempts)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(outcomes.count("created"), 2)
        self.assertEqual(outcomes.count("full"), attempts - 2)
        self.assertEqual(Registration.objects.filter(event=event).count(), 2)
