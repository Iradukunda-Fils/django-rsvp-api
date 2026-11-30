"""Test runner for `manage.py test` (configured via TEST_RUNNER)."""

import logging

from django.test.runner import DiscoverRunner


class QuietDiscoverRunner(DiscoverRunner):
    """
    DiscoverRunner that silences the per-request access log, which would
    otherwise print one JSON line per test request. Warnings and errors still
    print. Tests that assert on the access log use assertLogs(), which lowers
    the level for the duration of the block.
    """

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        logging.getLogger("meetuppass.request").setLevel(logging.WARNING)
