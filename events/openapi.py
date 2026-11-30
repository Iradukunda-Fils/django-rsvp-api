"""
OpenAPI documentation building blocks for the events API.

Nothing here affects request handling. The serializers describe the error
envelope produced by events.exceptions.api_exception_handler, which the
schema generator cannot infer. Error examples are built from the exception
classes themselves, so documented codes cannot drift from the code that
raises them.
"""

from drf_spectacular.utils import OpenApiExample, OpenApiParameter, OpenApiResponse
from rest_framework import serializers
from rest_framework.exceptions import APIException

from events.exceptions import IDEMPOTENCY_KEY_MAX_LENGTH


class ErrorSerializer(serializers.Serializer):
    code = serializers.CharField(help_text="Stable machine-readable error code, e.g. `event_full`.")
    message = serializers.CharField(help_text="Human-readable explanation. Do not parse.")
    details = serializers.DictField(
        child=serializers.ListField(child=serializers.CharField()),
        required=False,
        help_text="Per-field validation messages. Present only when `code` is `validation_error`.",
    )


class ErrorResponseSerializer(serializers.Serializer):
    error = ErrorSerializer()

    class Meta:
        # Component name in the schema: #/components/schemas/ErrorResponse
        ref_name = "ErrorResponse"


IDEMPOTENCY_KEY_HEADER = OpenApiParameter(
    name="Idempotency-Key",
    # Same bounds the view enforces (missing_idempotency_key / invalid_idempotency_key).
    type={"type": "string", "minLength": 1, "maxLength": IDEMPOTENCY_KEY_MAX_LENGTH},
    location=OpenApiParameter.HEADER,
    required=True,
    description=(
        "Client-generated key, unique per logical registration attempt (a UUID is ideal). "
        "Leading and trailing whitespace is ignored. Resending the same key with the same "
        "`attendee_email` returns the original registration with `200` and books no new seat."
    ),
    examples=[OpenApiExample("UUID key", value="5f0c6f8e-2b7a-4c1e-9d3f-1a2b3c4d5e6f")],
)


def error_example(exc_class: type[APIException], message: str | None = None) -> OpenApiExample:
    """
    An example error body for an exception class. Pass `message` when the
    real message is formatted at runtime (DRF's parse and media-type errors).
    """
    code = exc_class.default_code
    return OpenApiExample(
        name=code,
        value={"error": {"code": code, "message": message or str(exc_class.default_detail)}},
        response_only=True,
    )


VALIDATION_ERROR_EXAMPLE = OpenApiExample(
    name="validation_error",
    value={
        "error": {
            "code": "validation_error",
            "message": "Request payload failed validation.",
            "details": {"attendee_email": ["Enter a valid email address."]},
        }
    },
    response_only=True,
)


def error_response(description: str, *examples: OpenApiExample) -> OpenApiResponse:
    return OpenApiResponse(response=ErrorResponseSerializer, description=description, examples=list(examples))
