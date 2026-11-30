# MeetupPass

A reference Django REST API for developer meetup seat reservations. It shows these production patterns in a small codebase:

- Concurrency-safe seat reservation (`select_for_update()` inside `transaction.atomic()`)
- Idempotent writes via the `Idempotency-Key` header
- N+1-free list endpoint (`Count` + `Q` annotations, cursor pagination)
- `/healthz/` with a live database check
- `X-Request-ID` correlation in structured JSON logs
- Environment-based configuration with secure defaults when `DEBUG` is off
- A consistent JSON error contract
- OpenAPI 3 schema and Swagger UI (drf-spectacular), with tests that keep the docs in sync with the code

Stack: Python 3.12+, Django 5.2, Django REST Framework, drf-spectacular, PostgreSQL (SQLite fallback), Gunicorn.

## Layout

```
meetuppass/            project package
  settings.py          env-driven configuration
  observability.py     request-ID middleware, log filter, JSON formatter
  views.py             /healthz/ and JSON 404/500 handlers
  urls.py              API, /healthz/, /api/schema/, /api/docs/
  openapi.py           project-wide schema conventions (X-Request-ID on every operation)
  testing/             test infrastructure: quiet runner, OpenAPI contract client
  tests/               project-level tests: operational, protocol errors, API docs
events/                the only app
  models.py            Event, Registration, DB constraints
  services.py          business logic: reservation, availability queries
  views.py             thin HTTP layer
  serializers.py       input validation and output shape
  exceptions.py        domain errors and the error-response handler
  pagination.py        cursor pagination, capped page size
  openapi.py           schema-only helpers: error envelope, headers, examples
  demo.py              declarative demo dataset and seeding logic
  management/commands/seed_demo.py   CLI for demo.py: seed, --reset, --remove
  tests/               app tests: factories, registration, events, concurrency, demo data
```

## API

| Method | Path                                  | Notes                                            |
|--------|---------------------------------------|--------------------------------------------------|
| GET    | `/api/v1/events/`                     | Published events with `confirmed_count`, `seats_remaining`. Cursor-paginated, `?page_size=` 1-100 (default 20) |
| GET    | `/api/v1/events/{slug}/`              | Single published event                           |
| POST   | `/api/v1/events/{slug}/registrations/` | Create a registration (reserve a seat). Requires `Idempotency-Key` header |
| GET    | `/healthz/`                           | `200 {"status": "ok"}` or `503`                  |
| GET    | `/api/schema/`                        | OpenAPI 3 schema (YAML; `?format=json` for JSON) |
| GET    | `/api/docs/`                          | Swagger UI                                       |

Registration responses:

| Status | Meaning                                                        | `error.code`              |
|--------|----------------------------------------------------------------|---------------------------|
| 201    | Registration created                                           |                           |
| 200    | Replay: the key was already used; the original is returned     |                           |
| 400    | Missing (or blank) `Idempotency-Key`                           | `missing_idempotency_key` |
| 400    | `Idempotency-Key` longer than 255 characters                   | `invalid_idempotency_key` |
| 400    | Body is not valid JSON                                         | `parse_error`             |
| 400    | Invalid fields                                                 | `validation_error`        |
| 404    | No published event with this slug                              | `event_not_found`         |
| 409    | No seats remaining                                             | `event_full`              |
| 409    | Email already holds a confirmed seat for this event            | `duplicate_registration`  |
| 415    | Body is not `application/json`                                 | `unsupported_media_type`  |
| 422    | Key reused with a different `attendee_email`                   | `idempotency_key_reused`  |

The event endpoints return `404 event_not_found` for an unknown or unpublished slug, and the list returns `400 invalid_cursor` for a malformed `cursor`. Every response carries `X-Request-ID`.

`201` has no `Location` header because registrations are not individually addressable. There is no public read endpoint, which keeps attendee emails private. The response body is the created resource.

Error shape:

```json
{"error": {"code": "event_full", "message": "This event has no seats remaining."}}
```

## API documentation (Swagger UI)

Open http://localhost:8000/api/docs/ for interactive docs. Use "Try it out" on **Reserve a seat** to send a real request: fill in `slug` (for example `postgres-performance-clinic`), an `Idempotency-Key`, and the JSON body.

The schema is generated from the code by [drf-spectacular](https://drf-spectacular.readthedocs.io/), the OpenAPI 3 generator the DRF documentation recommends:

```bash
curl -s http://localhost:8000/api/schema/                # YAML
curl -s "http://localhost:8000/api/schema/?format=json"  # JSON
python manage.py spectacular --validate --fail-on-warn --file schema.yaml   # offline, as in CI
```

- The `Idempotency-Key` header, every status code, and the `{"error": {...}}` envelope are declared in `events/openapi.py` and `events/views.py`. `X-Request-ID` is added to every operation by `meetuppass/openapi.py`. Error examples are built from the exception classes in `events/exceptions.py`.
- The tests verify both directions: every response in the test suite must match the schema, and every response the schema documents must be reachable. See [Tests](#tests).
- Swagger UI assets load from jsDelivr, pinned to `swagger-ui-dist@5.36.0` (see `SPECTACULAR_SETTINGS` in `settings.py`). Browsers need internet access to render `/api/docs/`. The schema endpoint works offline.
- `/healthz/` is an operational probe and is not part of the schema.

See [docs/api-docs-plan.md](docs/api-docs-plan.md) for the design decisions and [docs/api-design-review.md](docs/api-design-review.md) for the REST and contract review.

## Local setup: virtual environment (SQLite)

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export DJANGO_DEBUG=1          # dev mode: insecure key allowed, localhost hosts
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

To use PostgreSQL instead, also export `DATABASE_URL=postgres://user:pass@localhost:5432/meetuppass`.

## Local setup: Docker (PostgreSQL + Gunicorn)

```bash
docker compose up -d --build                     # runs migrations on start
docker compose exec web python manage.py seed_demo
docker compose logs -f web                       # JSON request logs
```

The `web` container runs with `DJANGO_DEBUG=0` to match production behavior. Only the SSL redirect and HSTS are turned off, because no TLS proxy runs locally.

## Demo data

`python manage.py seed_demo` loads a small dataset in which each event shows one API behaviour:

| Event (slug) | Seats taken | Shows |
|---|---|---|
| `django-orm-deep-dive` | 3 / 50 | non-zero `confirmed_count` |
| `async-python-in-production` | 0 / 30 | an empty event |
| `postgres-performance-clinic` | 0 / 2 | the walkthrough below: fill it, then `409 event_full` |
| `htmx-hands-on-workshop` | 3 / 3 | sold out: `seats_remaining: 0`, `409 event_full` |
| `django-community-sprint` | draft | absent from the list; `404 event_not_found` |

```bash
python manage.py seed_demo            # create or update; safe to repeat
python manage.py seed_demo --reset    # also delete registrations made during a demo
python manage.py seed_demo --remove   # delete the demo events entirely
```

- **Idempotent:** events are matched by slug. A re-run restores their declared title, capacity and visibility, and moves start dates forward so the demo never goes stale. Registrations made during a demo are kept unless you pass `--reset`.
- **Same rules as real traffic:** seeded attendees are registered through `services.register_attendee()` with a deterministic `Idempotency-Key`. A re-run replays them instead of duplicating them.
- **All or nothing:** seeding runs in one transaction. If a seeded attendee conflicts with data created through the API, the command fails, nothing changes, and the error suggests `--reset`.
- **Scoped:** only the events listed in `events/demo.py` are touched. Your own events and their registrations are never modified.
- **Guarded:** the command creates public, published events, so it refuses to run with `DEBUG` off unless `DJANGO_DEMO_DATA=1`. The Docker Compose stack sets this flag.

To change the demo, edit `DEMO_EVENTS` in `events/demo.py`. The tests in `events/tests/test_seed_demo.py` check the dataset's invariants: unique slugs, attendees within capacity, and no clash with the walkthrough's emails.

## Demo walkthrough

```bash
BASE=http://localhost:8000
EVENT=postgres-performance-clinic   # capacity=2
```

Reset the demo state (safe to repeat):

```bash
python manage.py seed_demo --reset
# or: docker compose exec web python manage.py seed_demo --reset
```

1. List events (one SQL query):

```bash
curl -s $BASE/api/v1/events/
```

2. Register with an `Idempotency-Key` (201):

```bash
curl -i -X POST $BASE/api/v1/events/$EVENT/registrations/ \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-key-1" \
  -d '{"attendee_name": "Ada Lovelace", "attendee_email": "ada@example.com"}'
```

3. Replay the same key, as a client retrying after a timeout would (200, same `id`, no new row):

```bash
curl -i -X POST $BASE/api/v1/events/$EVENT/registrations/ \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-key-1" \
  -d '{"attendee_name": "Ada Lovelace", "attendee_email": "ada@example.com"}'
```

4. Fill the last seat, then hit the capacity limit (201, then 409):

```bash
curl -i -X POST $BASE/api/v1/events/$EVENT/registrations/ \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-key-2" \
  -d '{"attendee_name": "Grace Hopper", "attendee_email": "grace@example.com"}'

curl -i -X POST $BASE/api/v1/events/$EVENT/registrations/ \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-key-3" \
  -d '{"attendee_name": "Linus Torvalds", "attendee_email": "linus@example.com"}'
```

5. Missing idempotency key (400):

```bash
curl -i -X POST $BASE/api/v1/events/$EVENT/registrations/ \
  -H "Content-Type: application/json" \
  -d '{"attendee_name": "Ada Lovelace", "attendee_email": "ada@example.com"}'
```

6. Check seat counts:

```bash
curl -s $BASE/api/v1/events/$EVENT/
```

7. Health check with a caller-supplied request ID (echoed in the response header and in the logs):

```bash
curl -i $BASE/healthz/ -H "X-Request-ID: demo-trace-001"
```

To demonstrate the 503: `docker compose stop db`, repeat the request, then `docker compose start db`.

8. Concurrent burst against a fresh `capacity=2` event: exactly two 201s, the rest 409:

```bash
python manage.py seed_demo --reset
for i in $(seq 1 10); do
  curl -s -o /dev/null -w "%{http_code}\n" -X POST $BASE/api/v1/events/$EVENT/registrations/ \
    -H "Content-Type: application/json" \
    -H "Idempotency-Key: burst-$i" \
    -d "{\"attendee_name\": \"Dev $i\", \"attendee_email\": \"dev$i@example.com\"}" &
done; wait
```

## Tests

```bash
DJANGO_DEBUG=1 python manage.py test                              # SQLite
DJANGO_DEBUG=1 python manage.py test events                       # one app
DJANGO_DEBUG=1 python manage.py test meetuppass.tests.test_api_docs  # one module
DJANGO_DEBUG=1 python manage.py test --exclude-tag slow           # skip slow tests
docker compose run --rm web python manage.py test                 # PostgreSQL
```

Layout: one module per concern, discovered by Django's `test*.py` pattern.

| Module | Covers |
|---|---|
| `meetuppass/testing/openapi.py` | **Contract client** (infrastructure, not tests): `APIContractTestCase` validates every response against the OpenAPI schema |
| `meetuppass/testing/runner.py` | `QuietDiscoverRunner`: silences per-request access logs |
| `events/tests/factories.py` | `make_event()`, `make_registration()` test-data helpers |
| `events/tests/test_registration_api.py` | registrations: success, idempotency, domain rules, input validation, limits matching DB columns |
| `events/tests/test_event_api.py` | list/detail: single-query list, ordering, cursor walk, `page_size` rules, `event_not_found` |
| `events/tests/test_concurrency.py` | threaded overbooking test (tags `postgres`, `slow`) |
| `events/tests/test_seed_demo.py` | demo dataset invariants; `seed_demo` idempotency, reset, remove, isolation, guard, rollback; seeded states via the API |
| `meetuppass/tests/test_operational.py` | `/healthz/`, `X-Request-ID`, protocol errors (405, 406, unknown URL, trailing slash) |
| `meetuppass/tests/test_api_docs.py` | schema and Swagger UI serving, OpenAPI validity, conventions, public-field snapshot, every documented response reachable |
| `meetuppass/tests/test_contract_client.py` | the contract client rejects each kind of violation |

**Zero-trust contract testing.** API test classes subclass `APIContractTestCase`, which uses Django's `client_class` hook to swap in `OpenAPIContractClient`. Every response to a documented operation must have a documented status, a body that strictly matches the schema, and documented error codes and required headers. Strict means undeclared fields, wrong types, bad formats and unknown enum values all fail. A test does not need to remember to check the contract. `DocumentedResponsesAreReachableTests` checks the opposite direction: every documented `(operation, status, error code)` must actually be produced. A schema that promises a response the API never sends fails.

The PostgreSQL run also executes `ConcurrentReservationTests`, which starts 10 threads with separate database connections against a `capacity=2` event and asserts that exactly two reservations succeed. SQLite skips this test.

## Configuration

| Variable                     | Default (`DEBUG` off)  | Purpose                                     |
|------------------------------|------------------------|---------------------------------------------|
| `DJANGO_DEBUG`               | `0`                    | `1` enables dev mode                        |
| `DJANGO_SECRET_KEY`          | required               | Startup fails if unset in production        |
| `ALLOWED_HOSTS`              | empty (reject all)     | Comma-separated                             |
| `DATABASE_URL`               | `sqlite:///db.sqlite3` | Any `dj-database-url` URL                   |
| `CSRF_TRUSTED_ORIGINS`       | empty                  | Comma-separated                             |
| `DJANGO_SECURE_SSL_REDIRECT` | `1`                    | `/healthz/` is exempt                       |
| `DJANGO_SECURE_HSTS_SECONDS` | `3600`                 | Raise once HTTPS is confirmed               |
| `DB_CONN_MAX_AGE`            | `60`                   | Persistent connections, with health checks  |
| `DJANGO_LOG_LEVEL`           | `INFO`                 |                                             |
| `DJANGO_DEMO_DATA`           | `0` (on when `DEBUG`)  | Allows `manage.py seed_demo`                |
| `WEB_CONCURRENCY`            | `3` (image)            | Gunicorn worker count                       |

See [ARCHITECTURE.md](ARCHITECTURE.md) for the design rationale.
