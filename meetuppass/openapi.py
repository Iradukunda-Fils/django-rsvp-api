"""
Project-wide OpenAPI conventions, applied to every operation.

RequestIDMiddleware runs on every request, so its header belongs in every
operation's contract: optional on the request, always present on the response.
"""

from drf_spectacular.openapi import AutoSchema as SpectacularAutoSchema
from drf_spectacular.utils import OpenApiParameter

from meetuppass.observability import REQUEST_ID_HEADER, REQUEST_ID_PATTERN

REQUEST_ID_REQUEST_HEADER = OpenApiParameter(
    name=REQUEST_ID_HEADER,
    type={"type": "string", "pattern": REQUEST_ID_PATTERN},
    location=OpenApiParameter.HEADER,
    required=False,
    description=(
        "Optional correlation ID, echoed in the response and attached to every server log line "
        "for this request. Values that do not match the pattern are replaced by a generated ID."
    ),
)

REQUEST_ID_RESPONSE_HEADER = OpenApiParameter(
    name=REQUEST_ID_HEADER,
    type={"type": "string", "pattern": REQUEST_ID_PATTERN},
    location=OpenApiParameter.HEADER,
    required=True,
    response=True,  # documented as a header on every response of the operation
    description="The caller's X-Request-ID if it was well-formed, otherwise a generated 32-character hex ID.",
)


class AutoSchema(SpectacularAutoSchema):
    global_parameters = [REQUEST_ID_REQUEST_HEADER, REQUEST_ID_RESPONSE_HEADER]

    def get_override_parameters(self):
        return [*super().get_override_parameters(), *self.global_parameters]
