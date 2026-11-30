"""Operational endpoints, cross-cutting middleware, and protocol-level errors."""

from django.test import TestCase
from django.urls import reverse

from events.tests.factories import make_event


class HealthCheckTests(TestCase):
    def test_healthz_returns_200(self):
        response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})


class RequestIDTests(TestCase):
    def test_request_id_is_echoed_and_logged(self):
        with self.assertLogs("meetuppass.request", level="INFO") as logs:
            response = self.client.get("/healthz/", headers={"X-Request-ID": "demo-123"})
        self.assertEqual(response["X-Request-ID"], "demo-123")
        self.assertEqual(logs.records[0].request_id, "demo-123")

    def test_request_id_is_generated_when_missing(self):
        response = self.client.get("/healthz/")
        self.assertRegex(response["X-Request-ID"], r"^[0-9a-f]{32}$")

    def test_malformed_request_id_is_replaced(self):
        response = self.client.get("/healthz/", headers={"X-Request-ID": "bad id with spaces"})
        self.assertRegex(response["X-Request-ID"], r"^[0-9a-f]{32}$")


class ProtocolErrorTests(TestCase):
    """
    Framework-level errors the schema states once in its description rather
    than per operation. They must still use the JSON error envelope.
    """

    def assertEnvelope(self, response, status_code, code):
        self.assertEqual(response.status_code, status_code)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertEqual(response.json()["error"]["code"], code)

    def test_wrong_method_returns_405_with_allow_header(self):
        make_event(slug="clinic")
        response = self.client.get(reverse("event-registrations", args=["clinic"]))
        self.assertEnvelope(response, 405, "method_not_allowed")
        self.assertIn("POST", response["Allow"])

    def test_unsatisfiable_accept_returns_406(self):
        response = self.client.get(reverse("event-list"), headers={"Accept": "text/html"})
        self.assertEnvelope(response, 406, "not_acceptable")

    def test_unknown_url_returns_json_404(self):
        self.assertEnvelope(self.client.get("/api/v1/nope/"), 404, "not_found")

    def test_missing_trailing_slash_redirects_permanently(self):
        response = self.client.get("/api/v1/events")
        self.assertRedirects(response, "/api/v1/events/", status_code=301, fetch_redirect_response=False)
