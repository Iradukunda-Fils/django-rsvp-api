"""
Domain errors and the API error contract.

Every error response has the shape:
    {"error": {"code": "<machine_code>", "message": "<human text>", "details": {...}?}}
"""

from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.views import exception_handler


IDEMPOTENCY_KEY_MAX_LENGTH = 255  # matches Registration.idempotency_key


class MissingIdempotencyKey(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "missing_idempotency_key"
    default_detail = "The Idempotency-Key header is required."


class InvalidIdempotencyKey(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "invalid_idempotency_key"
    default_detail = f"The Idempotency-Key header must be at most {IDEMPOTENCY_KEY_MAX_LENGTH} characters."


class InvalidCursor(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "invalid_cursor"
    default_detail = "The cursor is invalid. Use the `next` or `previous` link from a previous page."


class EventNotFound(APIException):
    status_code = status.HTTP_404_NOT_FOUND
    default_code = "event_not_found"
    default_detail = "No published event exists with this slug."


class EventFull(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "event_full"
    default_detail = "This event has no seats remaining."


class DuplicateRegistration(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "duplicate_registration"
    default_detail = "This email already holds a confirmed registration for this event."


class IdempotencyKeyReused(APIException):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    default_code = "idempotency_key_reused"
    default_detail = "This Idempotency-Key was already used with a different attendee_email."


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None  # Unhandled: Django returns the JSON 500 from handler500.

    if isinstance(exc, ValidationError):
        error = {
            "code": "validation_error",
            "message": "Request payload failed validation.",
            "details": response.data,
        }
    else:
        detail = response.data.get("detail", "")
        error = {"code": getattr(detail, "code", "error"), "message": str(detail)}

    response.data = {"error": error}
    return response
