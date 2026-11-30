"""Project-level views: health check and JSON fallbacks for 404/500."""

import logging

from django.db import DatabaseError, connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)


@require_GET
def healthz(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except DatabaseError:
        logger.exception("health check failed: database unreachable")
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})


def not_found(request, exception):
    return JsonResponse({"error": {"code": "not_found", "message": "Resource not found."}}, status=404)


def server_error(request):
    return JsonResponse({"error": {"code": "server_error", "message": "Internal server error."}}, status=500)
