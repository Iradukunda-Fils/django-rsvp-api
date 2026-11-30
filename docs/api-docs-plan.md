# Implementation plan: OpenAPI schema and Swagger UI

Status: implemented, then revised by [api-design-review.md](api-design-review.md). The review renamed the registration endpoint, added error codes, and introduced contract testing. Where the two differ, the review is current.

## Goal

Publish a machine-readable OpenAPI 3 description of the MeetupPass API and an interactive Swagger UI, using the tooling the Django REST Framework documentation recommends. The schema must describe the real contract (headers, status codes, error envelope) and must not drift from the code.

## Tool choice

| Option | Verdict |
|---|---|
| **drf-spectacular** | **Chosen.** OpenAPI 3.0, recommended in the [DRF schema docs](https://www.django-rest-framework.org/api-guide/schemas/), actively maintained, ships Swagger UI and ReDoc views, has a `--validate --fail-on-warn` CI mode. |
| DRF built-in `generateschema` / `get_schema_view` | Deprecated by DRF in favour of third-party packages. No Swagger UI. |
| drf-yasg | Generates Swagger 2.0 (OpenAPI 2) only. |

Pinned: `drf-spectacular==0.30.0` (pulls `jsonschema`, `PyYAML`, `uritemplate`, `inflection`).

## Constraints found in the current code

1. **No `TEMPLATES` setting.** `SpectacularSwaggerView` renders a Django template, so a `DjangoTemplates` backend with `APP_DIRS=True` is needed. No context processors are needed: the project has no auth, sessions or messages.
2. **No `django.contrib.staticfiles`.** Swagger UI assets load from the jsDelivr CDN, which is drf-spectacular's default and needs no static files. Self-hosting through `drf-spectacular-sidecar` would add `staticfiles` and WhiteNoise. That is out of scope (see Non-goals).
3. **The default CDN URL uses `swagger-ui-dist@latest`.** It is not reproducible, because the UI can change under a demo without a code change. Pin `swagger-ui-dist@5.36.0`. That version was checked to serve the bundle, preset, CSS and favicon.
4. **JSON-only renderers and empty auth.** The spectacular views declare their own renderers. They inherit `DEFAULT_AUTHENTICATION_CLASSES = []` and `AllowAny`, so docs are public like the API. With no session auth, Swagger UI "Try it out" POSTs need no CSRF token.
5. **Custom error envelope.** `events.exceptions.api_exception_handler` rewrites every DRF error to `{"error": {"code", "message", "details?"}}`. The generator cannot see this, so error responses must be declared explicitly.
6. **`Idempotency-Key` is read from `request.headers`**, which the generator cannot infer. It is declared as a required header parameter.
7. **`/healthz/` is a plain Django view.** It is an operational probe, not part of the versioned API contract, so it stays out of the schema. The README documents it.

## Design

### URLs (project level, `meetuppass/urls.py`)

| Path | View | Purpose |
|---|---|---|
| `/api/schema/` | `SpectacularAPIView` | OpenAPI document. YAML by default, `?format=json` for JSON |
| `/api/docs/` | `SpectacularSwaggerView` | Swagger UI pointed at `/api/schema/` |

These routes are outside `/api/v1/` because they describe the API rather than belong to one version of it.

### Settings

- `INSTALLED_APPS += ["drf_spectacular"]`, which supplies the templates.
- `TEMPLATES`: one `DjangoTemplates` backend with `APP_DIRS=True`.
- `REST_FRAMEWORK["DEFAULT_SCHEMA_CLASS"] = "drf_spectacular.openapi.AutoSchema"`.
- `SPECTACULAR_SETTINGS`:
  - `TITLE`, `DESCRIPTION` (idempotency and error contract summary), `VERSION = "1.0.0"`.
  - `SERVE_INCLUDE_SCHEMA = False`, so the schema endpoint is not listed in itself.
  - `COMPONENT_SPLIT_REQUEST = True`, so request and response components stay separate and read-only fields never appear in request bodies.
  - `SCHEMA_PATH_PREFIX = r"/api/v1"`, which gives operation tags derived from the path (`events`).
  - `ENUM_NAME_OVERRIDES = {"RegistrationStatusEnum": "events.models.Registration.Status"}`, a stable component name instead of the generic `StatusEnum`.
  - `SWAGGER_UI_DIST` and `SWAGGER_UI_FAVICON_HREF` pinned to `swagger-ui-dist@5.36.0`.
  - `SWAGGER_UI_SETTINGS`: `deepLinking`, `displayRequestDuration`, `displayOperationId: False`.

### Schema annotations: `events/openapi.py`

One module owns everything that exists only for documentation, so views stay thin:

- `ErrorSerializer` / `ErrorResponseSerializer`: the error envelope as an OpenAPI component (`ErrorResponse`). `details` is optional and present only for `validation_error`.
- `IDEMPOTENCY_KEY_HEADER`: required `OpenApiParameter` in the header.
- `error_example(exc_class)`: builds an `OpenApiExample` from an exception class's `default_code` and `default_detail`. The documented error codes and messages therefore come from `events/exceptions.py` and cannot drift.
- `error_response(description, *exc_classes)`: an `OpenApiResponse` with the `ErrorResponse` schema and one example per exception.

`events/views.py` applies `@extend_schema` with a summary, a description, the request serializer, the responses for each status code, and the header parameter.

| Operation | Documented responses |
|---|---|
| `GET /api/v1/events/` | 200 paginated `Event` list (cursor + `page_size` params), 400 `invalid_cursor` |
| `GET /api/v1/events/{slug}/` | 200 `Event`, 404 `event_not_found` |
| `POST /api/v1/events/{slug}/registrations/` | 201, 200 (replay), 400 (`missing_idempotency_key`, `invalid_idempotency_key`, `parse_error`, `validation_error`), 404 `event_not_found`, 409 (`event_full`, `duplicate_registration`), 415 `unsupported_media_type`, 422 `idempotency_key_reused` |

No runtime behaviour changes. The annotations only affect schema generation.

## Test architecture

The flat `events/tests.py` is replaced by test packages, one module per concern. Django's `DiscoverRunner` finds them by the `test*.py` pattern.

```
events/tests/
  __init__.py
  factories.py               make_event(), make_registration(): plain helpers, no extra dependency
  test_registration_api.py   POST /registrations/ behaviour and error contract
  test_event_api.py          list/detail: query count, filtering, pagination, 404 envelope
  test_concurrency.py        PostgreSQL-only threaded overbooking test, tagged "postgres"
meetuppass/tests/
  __init__.py
  test_operational.py        /healthz/, X-Request-ID propagation
  test_api_docs.py           schema endpoint, Swagger UI, schema validity, documented contract
meetuppass/testing/runner.py DiscoverRunner that silences per-request access logs
meetuppass/testing/openapi.py contract client (added by the review)
```

`meetuppass/testing/runner.py` replaces the `setUpModule` log silencing that every split module would otherwise repeat. `assertLogs` still captures the access log in the request-ID test, because it lowers the logger level for the duration of the block.

`test_api_docs.py` covers:

1. **Serving**: `/api/schema/` returns `application/vnd.oai.openapi` YAML, and `?format=json` returns OpenAPI `3.0.3` JSON with the configured title and version. `/api/docs/` returns HTML that references `/api/schema/` and the pinned Swagger UI version.
2. **Validity**: `manage.py spectacular --validate --fail-on-warn` succeeds. This is the same command CI runs. Generator warnings are reset first because drf-spectacular stores them globally.
3. **Contract**: the documented paths match the API exactly (no docs or health endpoints). The register operation has a required `Idempotency-Key` header and exactly the response codes the view can return. Every documented error example's `code` matches a real exception class. The request body uses the request component, and the `Event` component marks computed fields read-only.
4. **Drift**: one test per documented error code issues the real request and asserts the live response's status and code appear in the schema.

Commands:

```bash
DJANGO_DEBUG=1 python manage.py test                       # all tests, SQLite
DJANGO_DEBUG=1 python manage.py test --exclude-tag postgres
DJANGO_DEBUG=1 python manage.py spectacular --validate --fail-on-warn --file schema.yaml
docker compose run --rm web python manage.py test          # PostgreSQL
```

## Non-goals

- **Self-hosted Swagger assets (sidecar + WhiteNoise).** Worth doing for air-gapped deployments or a strict CSP. The CDN version is pinned, so switching later only changes settings.
- **ReDoc.** One documentation UI keeps the demo focused. It can be added with one `SpectacularRedocView` route.
- **Turning docs off in production.** The API is public and anonymous, so the schema reveals nothing that the endpoints do not. A deployment that wants docs hidden can drop the two routes.
- **Committing a generated `schema.yaml`.** The schema is generated from code at request time, and the tests verify it.

## Rollout checklist

1. Add `drf-spectacular` to `requirements.txt`.
2. Settings: app, templates, schema class, `SPECTACULAR_SETTINGS`.
3. `events/openapi.py`, then the view annotations.
4. Project URLs.
5. Split the tests, add the runner, and add `test_api_docs.py`.
6. Run the full suite on SQLite and PostgreSQL, plus `spectacular --validate --fail-on-warn`.
7. Open `/api/docs/` and run "Try it out" against the register endpoint.
8. Update README and ARCHITECTURE.
