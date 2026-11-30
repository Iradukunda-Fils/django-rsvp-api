"""
OpenAPI contract enforcement for the test suite.

Every response produced through `OpenAPIContractClient` for a documented
operation is checked against the generated schema:

  - the status code is documented for that operation;
  - the body validates against the documented schema, strictly: undocumented
    fields fail (additionalProperties: false), as do missing required fields,
    wrong types, and values outside an enum;
  - an error body's `error.code` is one of the codes documented for that status;
  - documented required response headers are present.

Test classes opt in by subclassing `APIContractTestCase` (Django's
`client_class` hook), so every request in those tests is a contract check;
no test has to remember to call a validator.

Requests to paths or methods the schema does not document (/healthz/, 405s)
pass through unchecked: they are outside the contract.

Formats: every format the schema uses (`uuid`, `email`, `date-time`, `uri`)
is enforced. jsonschema covers the first two; the last two are registered
below with standard-library checks instead of optional dependencies.
"""

import copy
import json
import re
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from urllib.parse import urlsplit

from django.test import Client, TestCase
from drf_spectacular.generators import SchemaGenerator
from jsonschema import Draft7Validator, Draft202012Validator, FormatChecker


class ContractViolation(AssertionError):
    """A response does not match the OpenAPI schema."""


@cache
def get_schema() -> dict:
    """The public OpenAPI schema, generated once per test process."""
    return SchemaGenerator().get_schema(request=None, public=True)


def to_strict_json_schema(node):
    """
    Convert an OpenAPI 3.0 schema object to a strict JSON Schema (draft 7).

    - `nullable: true` becomes a `null` type alternative (draft 7 has no `nullable`).
    - Objects with declared `properties` reject undeclared keys unless the
      schema says otherwise, so an undocumented response field is a failure.
    """
    if isinstance(node, list):
        return [to_strict_json_schema(item) for item in node]
    if not isinstance(node, dict):
        return node

    out = {}
    for key, value in node.items():
        if key == "nullable":
            continue
        if key == "properties":
            out[key] = {name: to_strict_json_schema(schema) for name, schema in value.items()}
        elif key in {"enum", "required", "example", "examples", "default", "description"}:
            out[key] = value  # literal values, not subschemas
        else:
            out[key] = to_strict_json_schema(value)

    if "properties" in node and "additionalProperties" not in node:
        out["additionalProperties"] = False
    if node.get("nullable"):
        if "type" in out:
            out["type"] = [out["type"], "null"]
            if "enum" in out and None not in out["enum"]:
                out["enum"] = [*out["enum"], None]
        else:
            out = {"anyOf": [out, {"type": "null"}]}
    return out


def _build_format_checker() -> FormatChecker:
    # The 2020-12 checker knows `uuid`; draft 7's does not.
    checker = copy.deepcopy(Draft202012Validator.FORMAT_CHECKER)

    @checker.checks("date-time", raises=ValueError)
    def is_datetime(value):
        # RFC 3339: date and time separated by "T", with a UTC offset or "Z".
        if not isinstance(value, str):
            return True
        if "T" not in value.upper():
            return False
        return datetime.fromisoformat(value).tzinfo is not None

    @checker.checks("uri")
    def is_uri(value):
        if not isinstance(value, str):
            return True
        parts = urlsplit(value)
        return bool(parts.scheme and parts.netloc)

    return checker


FORMAT_CHECKER = _build_format_checker()


@dataclass(frozen=True)
class Operation:
    path_template: str
    method: str
    spec: dict


@cache
def _path_matchers() -> list[tuple[re.Pattern, str]]:
    matchers = []
    for template in get_schema()["paths"]:
        parts = re.split(r"(\{[^}/]+\})", template)
        regex = "".join("[^/]+" if part.startswith("{") else re.escape(part) for part in parts)
        matchers.append((re.compile(f"^{regex}$"), template))
    return matchers


def find_operation(method: str, path: str) -> Operation | None:
    for pattern, template in _path_matchers():
        if pattern.match(path):
            spec = get_schema()["paths"][template].get(method.lower())
            return Operation(template, method.upper(), spec) if spec else None
    return None


@cache
def _body_validator(path_template: str, method: str, status_code: str, media_type: str) -> Draft7Validator:
    schema = get_schema()
    response_schema = schema["paths"][path_template][method.lower()]["responses"][status_code]["content"][media_type][
        "schema"
    ]
    # Wrapping in allOf keeps "#/components/..." resolvable against this root.
    root = {"allOf": [to_strict_json_schema(response_schema)], "components": to_strict_json_schema(schema["components"])}
    Draft7Validator.check_schema(root)
    return Draft7Validator(root, format_checker=FORMAT_CHECKER)


def documented_error_codes(response_spec: dict) -> set[str]:
    examples = response_spec.get("content", {}).get("application/json", {}).get("examples", {})
    return {example["value"]["error"]["code"] for example in examples.values() if "error" in example["value"]}


def validate_response(method: str, path: str, status_code: int, headers, body: bytes) -> Operation | None:
    """
    Raise ContractViolation if the response breaks the documented contract.
    Returns the matched operation, or None when the request is outside the contract.
    """
    operation = find_operation(method, path)
    if operation is None:
        return None
    where = f"{operation.method} {path} -> {status_code}"

    responses = operation.spec["responses"]
    status_key = str(status_code)
    if status_key not in responses:
        raise ContractViolation(f"{where}: status not documented (documented: {sorted(responses)})")
    response_spec = responses[status_key]

    for name, header_spec in response_spec.get("headers", {}).items():
        if header_spec.get("required") and name not in headers:
            raise ContractViolation(f"{where}: required response header {name!r} missing")

    content = response_spec.get("content")
    if not content:
        if body:
            raise ContractViolation(f"{where}: body returned but none documented")
        return operation

    media_type = headers.get("Content-Type", "").split(";")[0].strip()
    if media_type not in content:
        raise ContractViolation(f"{where}: Content-Type {media_type!r} not documented (documented: {sorted(content)})")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise ContractViolation(f"{where}: body is not valid JSON ({exc})") from exc

    validator = _body_validator(operation.path_template, operation.method, status_key, media_type)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.absolute_path))
    if errors:
        details = "\n".join(f"  at {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors)
        raise ContractViolation(f"{where}: body does not match schema\n{details}")

    codes = documented_error_codes(response_spec)
    if codes and isinstance(payload, dict) and "error" in payload:
        code = payload["error"].get("code")
        if code not in codes:
            raise ContractViolation(f"{where}: error code {code!r} not documented (documented: {sorted(codes)})")
    return operation


class OpenAPIContractClient(Client):
    """
    Django test client that validates every response against the schema.

    `observed` records (path_template, method, status, error_code) for each
    checked response, so tests can also prove documented responses are reachable.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.observed: set[tuple[str, str, str, str | None]] = set()

    def request(self, **request):
        response = super().request(**request)
        operation = validate_response(
            request["REQUEST_METHOD"], request["PATH_INFO"], response.status_code, response.headers, response.content
        )
        if operation is not None:
            code = None
            if response.status_code >= 400:
                code = json.loads(response.content).get("error", {}).get("code")
            self.observed.add((operation.path_template, operation.method, str(response.status_code), code))
        return response


class APIContractTestCase(TestCase):
    """TestCase whose `self.client` enforces the OpenAPI contract on every response."""

    client_class = OpenAPIContractClient
