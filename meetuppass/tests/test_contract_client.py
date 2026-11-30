"""
Tests for the contract checker itself (meetuppass/testing/openapi.py).

The whole suite relies on it to catch schema drift, so each rule is proven
to reject a bad response, not merely to accept a good one.
"""

import json

from django.test import SimpleTestCase

from meetuppass.testing.openapi import ContractViolation, to_strict_json_schema, validate_response

REGISTRATIONS = "/api/v1/events/clinic/registrations/"
LIST = "/api/v1/events/"

JSON = {"Content-Type": "application/json", "X-Request-ID": "abc"}

REGISTRATION = {
    "id": "0b1e8a5e-6f53-4a43-9a43-0c2f4b9d7a11",
    "event": "clinic",
    "attendee_name": "Ada",
    "attendee_email": "ada@example.com",
    "status": "CONFIRMED",
    "created_at": "2026-12-01T10:00:00Z",
}


def check(method, path, status_code, body, headers=JSON):
    return validate_response(method, path, status_code, headers, json.dumps(body).encode())


class AcceptsValidResponsesTests(SimpleTestCase):
    def test_valid_registration(self):
        self.assertIsNotNone(check("POST", REGISTRATIONS, 201, REGISTRATION))

    def test_null_pagination_links(self):
        self.assertIsNotNone(check("GET", LIST, 200, {"next": None, "previous": None, "results": []}))

    def test_documented_error(self):
        body = {"error": {"code": "event_full", "message": "This event has no seats remaining."}}
        self.assertIsNotNone(check("POST", REGISTRATIONS, 409, body))

    def test_paths_outside_the_contract_are_ignored(self):
        self.assertIsNone(check("GET", "/healthz/", 200, {"status": "ok"}))
        self.assertIsNone(check("GET", REGISTRATIONS, 405, {}))  # method not documented


class RejectsContractViolationsTests(SimpleTestCase):
    def assertViolation(self, fragment, *args, **kwargs):
        with self.assertRaisesMessage(ContractViolation, fragment):
            check(*args, **kwargs)

    def test_undocumented_status(self):
        self.assertViolation("status not documented", "POST", REGISTRATIONS, 418, {})

    def test_undocumented_field(self):
        self.assertViolation("Additional properties", "POST", REGISTRATIONS, 201, {**REGISTRATION, "secret": 1})

    def test_missing_required_field(self):
        body = {k: v for k, v in REGISTRATION.items() if k != "status"}
        self.assertViolation("'status' is a required property", "POST", REGISTRATIONS, 201, body)

    def test_value_outside_enum(self):
        self.assertViolation("is not one of", "POST", REGISTRATIONS, 201, {**REGISTRATION, "status": "PENDING"})

    def test_wrong_type(self):
        self.assertViolation("is not of type", "POST", REGISTRATIONS, 201, {**REGISTRATION, "attendee_name": 7})

    def test_null_where_not_nullable(self):
        self.assertViolation("None is not of type", "POST", REGISTRATIONS, 201, {**REGISTRATION, "event": None})

    def test_bad_uuid_format(self):
        self.assertViolation("is not a 'uuid'", "POST", REGISTRATIONS, 201, {**REGISTRATION, "id": "not-a-uuid"})

    def test_bad_datetime_format(self):
        for value in ("yesterday", "2026-12-01", "2026-12-01T10:00:00"):  # no time / no offset
            with self.subTest(created_at=value):
                self.assertViolation("is not a 'date-time'", "POST", REGISTRATIONS, 201, {**REGISTRATION, "created_at": value})

    def test_bad_uri_format(self):
        body = {"next": "not a url", "previous": None, "results": []}
        self.assertViolation("is not a 'uri'", "GET", LIST, 200, body)

    def test_undocumented_error_code(self):
        body = {"error": {"code": "made_up", "message": "x"}}
        self.assertViolation("error code 'made_up' not documented", "POST", REGISTRATIONS, 409, body)

    def test_error_code_documented_under_another_status(self):
        body = {"error": {"code": "event_full", "message": "x"}}  # documented for 409, not 404
        self.assertViolation("not documented", "POST", REGISTRATIONS, 404, body)

    def test_missing_required_response_header(self):
        self.assertViolation(
            "'X-Request-ID' missing", "POST", REGISTRATIONS, 201, REGISTRATION, headers={"Content-Type": "application/json"}
        )

    def test_undocumented_content_type(self):
        self.assertViolation(
            "Content-Type 'text/html' not documented",
            "POST",
            REGISTRATIONS,
            201,
            REGISTRATION,
            headers={"Content-Type": "text/html", "X-Request-ID": "abc"},
        )


class StrictConversionTests(SimpleTestCase):
    def test_nullable_becomes_null_type(self):
        self.assertEqual(to_strict_json_schema({"type": "string", "nullable": True}), {"type": ["string", "null"]})

    def test_nullable_ref_becomes_any_of(self):
        converted = to_strict_json_schema({"allOf": [{"$ref": "#/x"}], "nullable": True})
        self.assertEqual(converted, {"anyOf": [{"allOf": [{"$ref": "#/x"}]}, {"type": "null"}]})

    def test_objects_reject_undeclared_properties(self):
        converted = to_strict_json_schema({"type": "object", "properties": {"a": {"type": "string"}}})
        self.assertIs(converted["additionalProperties"], False)

    def test_explicit_additional_properties_are_kept(self):
        schema = {"type": "object", "additionalProperties": {"type": "string"}}
        self.assertEqual(to_strict_json_schema(schema), schema)
