from rest_framework.exceptions import NotFound
from rest_framework.pagination import CursorPagination

from events.exceptions import InvalidCursor


class EventCursorPagination(CursorPagination):
    """
    Cursor pagination: no COUNT(*) query and stable pages while rows are inserted.
    `id` breaks ties between events with the same start time.
    """

    ordering = ("starts_at", "id")
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100

    def decode_cursor(self, request):
        # DRF answers a malformed cursor with 404. The collection exists; the
        # query parameter is wrong, which is a client error: 400.
        try:
            return super().decode_cursor(request)
        except NotFound:
            raise InvalidCursor()

    def get_schema_operation_parameters(self, view):
        parameters = super().get_schema_operation_parameters(view)
        for parameter in parameters:
            if parameter["name"] == self.cursor_query_param:
                parameter["description"] = (
                    "Opaque cursor. Take it from a `next` or `previous` link; do not build it. "
                    "A malformed cursor returns `400 invalid_cursor`."
                )
            elif parameter["name"] == self.page_size_query_param:
                parameter["description"] = (
                    f"Results per page. Larger values are capped at {self.max_page_size}; "
                    f"non-numeric or non-positive values use the default ({self.page_size})."
                )
                parameter["schema"] = {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": self.max_page_size,
                    "default": self.page_size,
                }
        return parameters

    def get_paginated_response_schema(self, schema):
        # Schema only. DRF's default marks `next`/`previous` optional (this
        # response always includes them) and ships a malformed example URL.
        def link(description, cursor):
            return {
                "type": "string",
                "format": "uri",
                "nullable": True,
                "description": description,
                "example": f"https://api.example.org/api/v1/events/?{self.cursor_query_param}={cursor}",
            }

        return {
            "type": "object",
            "required": ["next", "previous", "results"],
            "properties": {
                "next": link("Link to the next page, or null on the last page.", "cD0yMDI2LTEyLTAx"),
                "previous": link("Link to the previous page, or null on the first page.", "cj0xJnA9MjAyNi0x"),
                "results": schema,
            },
        }
