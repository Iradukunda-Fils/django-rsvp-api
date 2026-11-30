# Architecture

## Request flow

```
client
  -> Gunicorn (sync workers, one request per thread)
  -> RequestIDMiddleware          assign/propagate X-Request-ID, access log line
  -> SecurityMiddleware, CommonMiddleware
  -> events/views.py              parse headers, validate body via serializer
  -> events/services.py           transaction, row lock, domain rules
  -> PostgreSQL                   constraints as the final safety net
```

## Why `services.py` is separate from views

Views translate HTTP to Python and back: read the `Idempotency-Key` header, validate the body, choose 200 or 201. They contain no business rules.

`services.register_attendee()` owns the reservation: transaction boundary, locking, idempotency, capacity, and duplicate checks. This gives three benefits:

- **One place to reason about correctness.** Locking and rule ordering are subtle. Keeping them in one function makes them reviewable in a single read.
- **Reuse outside HTTP.** A management command, an admin action, or a future background job can call the same function and get the same guarantees.
- **Testable without HTTP.** The concurrency test calls the service directly from threads.

`services.py` is a plain module with functions. It has no repository layer or service classes: the Django ORM already acts as the data-access layer.

## How `select_for_update()` prevents overbooking

Without a lock, two requests for the last seat can interleave:

```
A: SELECT count(*) ... -> 1 (capacity 2, one seat left)
B: SELECT count(*) ... -> 1
A: INSERT              -> 2 confirmed
B: INSERT              -> 3 confirmed   overbooked
```

`register_attendee()` starts with:

```python
with transaction.atomic():
    event = Event.objects.select_for_update().get(slug=..., is_published=True)
```

This issues `SELECT ... FOR UPDATE` on the event row. A second transaction requesting the same row blocks until the first commits or rolls back. Inside the lock, the idempotency lookup, the confirmed-seat count, and the insert run against a state no other reservation for that event can change. The sequence becomes:

```
A: lock event row
B: lock event row ... waits
A: count -> 1, INSERT, COMMIT (lock released)
B: lock acquired, count -> 2, raise EventFull -> 409
```

Properties:

- **Lock scope is one event.** Registrations for different events proceed in parallel.
- **Lock duration is short.** Three indexed queries and one insert. No network calls run inside the transaction.
- **The database is the backstop.** The partial unique index `(event, attendee_email) WHERE status = 'CONFIRMED'` and the unique `(event, idempotency_key)` constraint reject invalid rows even if a code path skips the service. The insert runs in a savepoint, so an `IntegrityError` becomes a clean 409 rather than a broken transaction.

SQLite ignores `FOR UPDATE`. In settings, SQLite connections use `transaction_mode = "IMMEDIATE"`, which takes the database write lock at `BEGIN`. The same serialization therefore holds in local development, at the cost of serializing all writes. `ConcurrentReservationTests` runs against PostgreSQL only.

## How idempotency handles retries

A client that times out cannot tell whether its request succeeded. A blind retry could book a second seat or receive a misleading "event full" error for a seat it already holds.

The protocol:

1. The client generates a unique key per logical operation (for example a UUID) and sends it as `Idempotency-Key`.
2. Under the event lock, the service looks up `(event, idempotency_key)` **before** checking capacity.
3. If the key exists and the email matches, the original registration is returned with **200**. No new row is written. This holds even if the event has filled up since.
4. If the key exists with a different email, the client has a bug (reused key). The service returns **422** instead of silently returning someone else's registration.
5. Otherwise the registration is created with **201**, and the key is stored on the row.

Because the lookup runs under the same row lock as the insert, two concurrent requests with the same key cannot both insert. The unique constraint enforces this at the database level as well.

Design choice: the key is stored on `Registration` rather than in a generic idempotency table that caches responses. This endpoint is the only one that needs idempotency, and the stored row is the response. If more endpoints need it, extract an `IdempotencyRecord(key, scope, request_hash, response_body, status)` table.

## Query design for the event list

```python
Event.objects.filter(is_published=True)
    .annotate(confirmed_count=Count("registrations", filter=Q(registrations__status="CONFIRMED")))
    .annotate(seats_remaining=F("capacity") - F("confirmed_count"))
```

This compiles to one `SELECT ... LEFT JOIN ... GROUP BY` statement. Serializers only read annotated attributes, so there is no per-row query. `CursorPagination` avoids the `COUNT(*)` query that page-number pagination issues, which makes the endpoint exactly one query. The test suite asserts this with `assertNumQueries(1)` at two dataset sizes. The `(event, status)` index serves both this join and the capacity count during reservation.

## Operational choices

- **`/healthz/`** runs `SELECT 1`. It returns 503 when the database is unreachable, so load balancers stop routing to the instance. It is exempt from the SSL redirect so plain-HTTP probes work.
- **Request IDs** are accepted from upstream (load balancer, API gateway) if well-formed, otherwise generated. They are stored in a `ContextVar`, added to every log record by `RequestIDFilter`, and returned in the `X-Request-ID` response header. A user can report the header value, and operators can find every log line for that request.
- **JSON logs** go to stdout, one object per line, so any log collector (CloudWatch, Loki, Datadog) can index them without parsing rules.
- **Configuration** follows twelve-factor principles. Production is the default: with `DJANGO_DEBUG` unset, startup fails without a secret key, `ALLOWED_HOSTS` rejects all hosts until configured, and HTTPS redirect, secure cookies, and HSTS are on.
- **Container:** a multi-stage build keeps compilers and pip caches out of the runtime image. The process runs as a non-root user. Gunicorn reads `WEB_CONCURRENCY` for its worker count.
- **No auth stack:** registration is anonymous by design. `django.contrib.auth`, sessions, and the browsable API are not installed, which keeps the middleware chain and attack surface small.

## API documentation

The OpenAPI 3 schema is generated at request time from the DRF views and serializers by drf-spectacular. It is served at `/api/schema/`, with Swagger UI at `/api/docs/`. The generator cannot see three things, so they are declared explicitly:

- **The `Idempotency-Key` header.** The view reads it from `request.headers`, not from a serializer.
- **The error envelope.** `api_exception_handler` reshapes every error after the view returns. `events/openapi.py` describes the envelope as an `ErrorResponse` component, and the view lists it for each 4xx status.
- **Error codes.** Examples are built from each exception class's `default_code` and `default_detail`, so renaming a code updates the docs.

`X-Request-ID` is a project-wide convention, so `meetuppass.openapi.AutoSchema` adds it to every operation: optional on the request with the middleware's exact pattern, and required on every response.

### Contract testing: the schema is verified, not trusted

A generated schema can still be wrong. An exception raised from a path the annotations don't mention, or a framework default such as DRF's 404 for a bad cursor, is invisible to the generator. The test suite therefore checks the schema in both directions:

- **Every response matches the schema.** API tests subclass `APIContractTestCase`. Its `client_class` (a Django test hook) is `OpenAPIContractClient`, which validates every response to a documented operation. The status must be documented, and the body must validate against a strict conversion of the OpenAPI schema: undeclared fields, wrong types, bad formats and unknown enum values fail. The error code must be documented for that status, and required response headers must be present. Every test that touches the API becomes a contract test.
- **Every documented response is reachable.** `DocumentedResponsesAreReachableTests` sends one request per documented `(operation, status, error code)` and requires that the observed set equals the documented set.
- **The public surface is pinned.** Because the schema follows the serializers, adding a field "documents" it automatically. A snapshot test of the response fields makes widening the surface a deliberate change.
- **The checker is tested.** `test_contract_client.py` proves that each rule rejects a bad response.
- `manage.py spectacular --validate --fail-on-warn` runs as a test, so an annotation the generator cannot resolve fails the build.

These checks were mutation-tested. Leaking a field, dropping a validation limit, forgetting to document a status, documenting a code the API never returns, and reverting either 404 fix were each caught.

### REST conventions

- Resources are nouns. A registration is created by `POST` to the event's `registrations` sub-collection. The URL contains no `register` verb.
- Status codes follow HTTP semantics. `201` means created and `200` means idempotent replay. `400` covers malformed input, including a bad cursor; DRF's default 404 for that case is overridden. `404` means the event doesn't exist, `409` a conflict with current state, `415` a wrong body media type, and `422` a key reused with a different payload.
- One condition has one error code everywhere (`event_not_found`).
- Validation limits are read from the model columns, so input that passes validation can always be stored.
- `201` carries no `Location` header because registrations are deliberately not addressable. A public read endpoint would expose attendee emails to anyone holding an ID.

The docs live outside `/api/v1/` because they describe the API, not one version of it. They are public because the API is anonymous, so the schema reveals nothing the endpoints don't.

## Demo data: why a management command

Django documents three ways to load data. Each was weighed against what a demo needs:

| Mechanism | Verdict |
|---|---|
| Fixtures (`loaddata`) | Rejected. Dates are absolute, so "next week" goes stale. They also need hard-coded UUID primary keys, and they insert rows directly, bypassing the capacity and idempotency rules. |
| Data migrations | Rejected. Migrations run on every database, production included, so demo events would be published for real. They suit reference data the application requires. |
| **Management command** | **Chosen.** Relative dates, one transaction, and registrations created through the same service as API traffic. It runs only when someone asks for it. |

The design follows the same split as the API:

- `events/demo.py` holds the **what**, a declarative `DEMO_EVENTS` tuple, and the **how**, `seed_demo_data()` and `remove_demo_data()`.
- `seed_demo` is a thin CLI: argument parsing, the production guard, and output.
- Events are upserted by slug. Attendees go through `services.register_attendee()` with a key derived from event and email (`demo-seed:<slug>:<email>`), so a re-run is a replay.
- `register_attendee()` only accepts published events, so drafts are published while their attendees are seeded and unpublished before commit. No other connection observes the intermediate state.
- The `DEMO_DATA_ENABLED` setting defaults to `DEBUG` and is overridable with `DJANGO_DEMO_DATA`. It stops the command from publishing fake events on a production database by accident.

## What to add as traffic grows

Roughly in the order they become necessary:

1. **PgBouncer (transaction pooling).** Each Gunicorn worker holds a database connection. At tens of instances this exhausts PostgreSQL's `max_connections`. With PgBouncer, set `DB_CONN_MAX_AGE=0` and disable server-side cursors.
2. **Rate limiting.** DRF throttles on the register endpoint, backed by a shared cache, to prevent a single client draining capacity.
3. **Redis caching for the event list.** The list is read-heavy and tolerates a few seconds of staleness. Cache the serialized page with a short TTL, or invalidate on registration.
4. **Read replicas.** Route list and detail reads to a replica with a database router. Reservations stay on the primary.
5. **Async task queue (Celery or RQ, or Django 6 tasks).** Confirmation emails, calendar invites, and webhooks must not run inside the reservation transaction. Enqueue them with `transaction.on_commit()`.
6. **Hot-event contention.** If one event receives thousands of concurrent requests, the single row lock becomes a queue. Options include a `seats_remaining` counter column decremented with a conditional `UPDATE ... WHERE seats_remaining > 0`, which avoids the `COUNT`, or a waitlist that accepts requests and confirms them asynchronously.
7. **Observability.** OpenTelemetry tracing with the request ID as a span attribute, plus metrics for registration outcomes (201/200/409 rates) and lock wait time.
