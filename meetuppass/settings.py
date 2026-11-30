"""
Settings are read from environment variables. With DJANGO_DEBUG unset the
project runs in production mode: a secret key is mandatory, ALLOWED_HOSTS
must be set explicitly, and HTTPS hardening is enabled.
"""

import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


DEBUG = env_bool("DJANGO_DEBUG", False)

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is off.")
    SECRET_KEY = "dev-only-insecure-key"

# Empty in production unless configured: Django rejects every Host header.
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1" if DEBUG else "")
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "rest_framework",
    "drf_spectacular",
    "events",
]

MIDDLEWARE = [
    "meetuppass.observability.RequestIDMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "meetuppass.urls"
TEST_RUNNER = "meetuppass.testing.runner.QuietDiscoverRunner"
WSGI_APPLICATION = "meetuppass.wsgi.application"

# Only used to render the Swagger UI page shipped by drf_spectacular. No
# context processors: the project has no auth, sessions or messages.
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    },
]

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=int(os.environ.get("DB_CONN_MAX_AGE", "60")),
        conn_health_checks=True,
    )
}
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    # SQLite ignores SELECT ... FOR UPDATE. IMMEDIATE transactions take the
    # write lock at BEGIN, which gives the same serialization guarantee.
    DATABASES["default"].setdefault("OPTIONS", {})["transaction_mode"] = "IMMEDIATE"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# `manage.py seed_demo` writes public, published events. It is allowed in
# development and must be switched on explicitly anywhere DEBUG is off.
DEMO_DATA_ENABLED = env_bool("DJANGO_DEMO_DATA", DEBUG)

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    # Public API: no sessions or users. Keeps django.contrib.auth out of the stack.
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_PAGINATION_CLASS": "events.pagination.EventCursorPagination",
    "EXCEPTION_HANDLER": "events.exceptions.api_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "meetuppass.openapi.AutoSchema",
}

# OpenAPI 3 schema at /api/schema/, Swagger UI at /api/docs/.
# https://drf-spectacular.readthedocs.io/en/latest/settings.html
SWAGGER_UI_DIST = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0"  # pinned, not @latest

SPECTACULAR_SETTINGS = {
    "TITLE": "MeetupPass API",
    "DESCRIPTION": (
        "Seat reservations for developer meetups.\n\n"
        "**Idempotency.** `POST /api/v1/events/{slug}/registrations/` requires an "
        "`Idempotency-Key` header. Retrying with the same key and email returns "
        "the original registration with `200` instead of booking a second seat.\n\n"
        "**Errors.** Every error response has the shape "
        '`{"error": {"code": "...", "message": "...", "details": {...}}}`. '
        "`details` is present only for `validation_error`.\n\n"
        "Protocol errors (`405 method_not_allowed`, `406 not_acceptable`) use the same "
        "envelope and are not repeated per operation.\n\n"
        "**Tracing.** Send `X-Request-ID` to correlate a request with server logs; "
        "it is echoed in the response (or generated when absent).\n\n"
        "**URLs** end with a slash. Collections are cursor-paginated."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "SCHEMA_PATH_PREFIX": r"/api/v1",
    "ENUM_NAME_OVERRIDES": {
        "RegistrationStatusEnum": "events.models.Registration.Status",
    },
    "SWAGGER_UI_DIST": SWAGGER_UI_DIST,
    "SWAGGER_UI_FAVICON_HREF": f"{SWAGGER_UI_DIST}/favicon-32x32.png",
    "SWAGGER_UI_SETTINGS": {
        "deepLinking": True,
        "displayRequestDuration": True,
        "displayOperationId": False,
    },
}

# Security hardening, active whenever DEBUG is off.
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
    SECURE_REDIRECT_EXEMPT = [r"^healthz/$"]
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_SECURE_HSTS_SECONDS", "3600"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

LOG_LEVEL = os.environ.get("DJANGO_LOG_LEVEL", "INFO").upper()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "request_id": {"()": "meetuppass.observability.RequestIDFilter"},
    },
    "formatters": {
        "json": {"()": "meetuppass.observability.JSONFormatter"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json",
            "filters": ["request_id"],
        },
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        # The request middleware already logs every response; keep
        # django.request for unhandled exceptions only.
        "django.request": {"level": "ERROR"},
    },
}
