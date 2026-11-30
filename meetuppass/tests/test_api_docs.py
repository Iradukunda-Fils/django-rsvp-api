"""
OpenAPI schema and Swagger UI.

Layers, from cheapest to strongest:
  1. Serving:      the schema and Swagger UI endpoints respond correctly.
  2. Validity:     the schema is valid OpenAPI and generates without warnings
                   (the same check CI runs via `manage.py spectacular`).
  3. Structure:    the schema documents the API's conventions (headers, ids, envelope).
  4. Completeness: every documented (operation, status, error code) is reachable.
                   The opposite direction, every live response is documented, is
                   enforced on all API tests by APIContractTestCase.
"""

import json
from io import StringIO

import yaml
from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from drf_spectacular.drainage import reset_generator_stats

from events.exceptions import (
    DuplicateRegistration,
    EventFull,
    EventNotFound,
    IdempotencyKeyReused,
    InvalidCursor,
    InvalidIdempotencyKey,
    MissingIdempotencyKey,
)
from events.tests.factories import make_event
from meetuppass.observability import REQUEST_ID_PATTERN
from meetuppass.testing.openapi import APIContractTestCase, documented_error_codes, get_schema

LIST_PATH = "/api/v1/events/"
DETAIL_PATH = "/api/v1/events/{slug}/"
REGISTRATIONS_PATH = "/api/v1/events/{slug}/registrations/"


def operations():
    for path, item in get_schema()["paths"].items():
        for method, operation in item.items():
            yield path, method, operation


class SchemaEndpointTests(SimpleTestCase):
    def test_serves_yaml_by_default(self):
        response = self.client.get(reverse("schema"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("application/vnd.oai.openapi"))
        self.assertEqual(yaml.safe_load(response.content)["openapi"], "3.0.3")

    def test_serves_json_with_format_parameter(self):
        response = self.client.get(reverse("schema"), {"format": "json"})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("application/vnd.oai.openapi+json"))
        info = json.loads(response.content)["info"]
        self.assertEqual(info["title"], settings.SPECTACULAR_SETTINGS["TITLE"])
        self.assertEqual(info["version"], settings.SPECTACULAR_SETTINGS["VERSION"])

    def test_served_schema_equals_generated_schema(self):
        # The endpoint and the offline generator must describe the same API.
        served = json.loads(self.client.get(reverse("schema"), {"format": "json"}).content)
        self.assertEqual(served["paths"], json.loads(json.dumps(get_schema()["paths"])))


class SwaggerUITests(SimpleTestCase):
    def test_renders_html_pointing_at_schema(self):
        response = self.client.get(reverse("swagger-ui"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/html"))
        self.assertContains(response, '<div id="swagger-ui"></div>', html=True)
        self.assertContains(response, f'url: "{reverse("schema")}"')

    def test_loads_pinned_swagger_ui_assets(self):
        dist = settings.SPECTACULAR_SETTINGS["SWAGGER_UI_DIST"]
        response = self.client.get(reverse("swagger-ui"))

        self.assertRegex(dist, r"swagger-ui-dist@\d+\.\d+\.\d+$")
        self.assertContains(response, f"{dist}/swagger-ui-bundle.js")
        self.assertContains(response, f"{dist}/swagger-ui.css")
        self.assertNotContains(response, "@latest")

    @override_settings(DEBUG=False)
    def test_available_when_debug_is_off(self):
        self.assertEqual(self.client.get(reverse("swagger-ui")).status_code, 200)
        self.assertEqual(self.client.get(reverse("schema")).status_code, 200)


class SchemaValidityTests(SimpleTestCase):
    def setUp(self):
        # drf-spectacular collects warnings in a process-wide registry.
        reset_generator_stats()
        self.addCleanup(reset_generator_stats)

    def test_schema_is_valid_openapi_and_generates_without_warnings(self):
        # Raises SchemaGenerationError or SchemaValidationError on failure.
        call_command("spectacular", "--validate", "--fail-on-warn", stdout=StringIO(), stderr=StringIO())


class SchemaStructureTests(SimpleTestCase):
    def test_documents_exactly_the_public_api(self):
        # No schema, docs or health endpoints: only the versioned API contract.
        self.assertEqual(set(get_schema()["paths"]), {LIST_PATH, DETAIL_PATH, REGISTRATIONS_PATH})

    def test_paths_are_nouns_without_verbs(self):
        verbs = {"register", "create", "get", "list", "update", "delete", "cancel"}
        for path in get_schema()["paths"]:
            with self.subTest(path=path):
                self.assertFalse(set(path.strip("/").split("/")) & verbs)

    def test_operation_ids_are_explicit_and_stable(self):
        ids = {(path, method): op["operationId"] for path, method, op in operations()}
        self.assertEqual(
            ids,
            {
                (LIST_PATH, "get"): "events_list",
                (DETAIL_PATH, "get"): "events_retrieve",
                (REGISTRATIONS_PATH, "post"): "registrations_create",
            },
        )

    def test_every_operation_documents_request_id_both_ways(self):
        for path, method, op in operations():
            with self.subTest(operation=f"{method.upper()} {path}"):
                header = next(p for p in op["parameters"] if p["name"] == "X-Request-ID")
                self.assertEqual((header["in"], header.get("required", False)), ("header", False))
                self.assertEqual(header["schema"]["pattern"], REQUEST_ID_PATTERN)
                for status_code, response in op["responses"].items():
                    self.assertTrue(response["headers"]["X-Request-ID"]["required"], status_code)

    def test_every_error_response_uses_the_envelope(self):
        for path, method, op in operations():
            for status_code, response in op["responses"].items():
                if status_code.startswith(("4", "5")):
                    with self.subTest(operation=f"{method.upper()} {path}", status=status_code):
                        self.assertEqual(
                            response["content"]["application/json"]["schema"],
                            {"$ref": "#/components/schemas/ErrorResponse"},
                        )
                        self.assertTrue(documented_error_codes(response), "error responses need code examples")

    def test_domain_errors_are_documented_under_their_status(self):
        expected = {
            REGISTRATIONS_PATH: (
                MissingIdempotencyKey,
                InvalidIdempotencyKey,
                EventNotFound,
                EventFull,
                DuplicateRegistration,
                IdempotencyKeyReused,
            ),
            DETAIL_PATH: (EventNotFound,),
            LIST_PATH: (InvalidCursor,),
        }
        for path, method, op in operations():
            for exc in expected[path]:
                with self.subTest(path=path, code=exc.default_code):
                    response = op["responses"].get(str(exc.status_code), {})
                    self.assertIn(exc.default_code, documented_error_codes(response))

    def test_idempotency_key_header_is_required_and_bounded(self):
        op = get_schema()["paths"][REGISTRATIONS_PATH]["post"]
        header = next(p for p in op["parameters"] if p["name"] == "Idempotency-Key")
        self.assertEqual((header["in"], header["required"]), ("header", True))
        self.assertEqual(header["schema"], {"type": "string", "minLength": 1, "maxLength": 255})

    def test_request_body_is_required_json_with_request_component(self):
        body = get_schema()["paths"][REGISTRATIONS_PATH]["post"]["requestBody"]
        self.assertTrue(body["required"])
        self.assertEqual(list(body["content"]), ["application/json"])
        self.assertEqual(
            body["content"]["application/json"]["schema"], {"$ref": "#/components/schemas/RegistrationCreateRequest"}
        )

    def test_public_response_fields_are_exactly(self):
        # The schema follows the serializers, so a field added there is
        # "documented" automatically. This snapshot makes widening the public
        # surface (e.g. exposing idempotency_key) a deliberate, reviewed change.
        schemas = get_schema()["components"]["schemas"]
        self.assertEqual(
            {name: sorted(schemas[name]["properties"]) for name in ("Event", "Registration", "Error")},
            {
                "Event": sorted(["id", "title", "slug", "starts_at", "capacity", "confirmed_count", "seats_remaining"]),
                "Registration": sorted(["id", "event", "attendee_name", "attendee_email", "status", "created_at"]),
                "Error": sorted(["code", "message", "details"]),
            },
        )

    def test_response_components_are_read_only(self):
        schemas = get_schema()["components"]["schemas"]
        for component in ("Event", "Registration"):
            for field, spec in schemas[component]["properties"].items():
                with self.subTest(component=component, field=field):
                    self.assertTrue(spec.get("readOnly"))


class DocumentedResponsesAreReachableTests(APIContractTestCase):
    """
    Drive one request per documented response, then require that what was
    observed equals what is documented. A response the schema promises but
    the API cannot produce fails here; one the API produces but the schema
    does not document already failed inside the contract client.
    """

    def documented(self):
        expected = set()
        for path, method, op in operations():
            for status_code, response in op["responses"].items():
                for code in documented_error_codes(response) or {None}:
                    expected.add((path, method.upper(), status_code, code))
        return expected

    def test_every_documented_response_is_reachable(self):
        event = make_event(slug="clinic", capacity=1)
        make_event(slug="draft", published=False)
        url = reverse("event-registrations", args=[event.slug])

        def post(body, key="key-1", content_type="application/json", target=url):
            headers = {"Idempotency-Key": key} if key is not None else {}
            return self.client.post(target, body, content_type=content_type, headers=headers)

        ada = {"attendee_name": "Ada", "attendee_email": "ada@example.com"}
        grace = {"attendee_name": "Grace", "attendee_email": "grace@example.com"}

        self.client.get(reverse("event-list"))  # 200
        self.client.get(reverse("event-list"), {"cursor": "garbage"})  # 400 invalid_cursor
        self.client.get(reverse("event-detail", args=["clinic"]))  # 200
        self.client.get(reverse("event-detail", args=["draft"]))  # 404 event_not_found
        post(ada)  # 201, takes the only seat
        post(ada)  # 200 replay
        post(ada, key=None)  # 400 missing_idempotency_key
        post(ada, key="k" * 256)  # 400 invalid_idempotency_key
        post("{bad", key="key-2")  # 400 parse_error
        post({"attendee_name": "Ada"}, key="key-2")  # 400 validation_error
        post(ada, target=reverse("event-registrations", args=["draft"]))  # 404 event_not_found
        post(grace, key="key-3")  # 409 event_full
        post(ada, key="key-4")  # 409 duplicate_registration
        post("hi", key="key-5", content_type="text/plain")  # 415 unsupported_media_type
        post(grace, key="key-1")  # 422 idempotency_key_reused

        self.assertEqual(self.client.observed, self.documented())
