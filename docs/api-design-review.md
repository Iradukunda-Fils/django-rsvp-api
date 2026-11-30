# API design and contract review

Scope: REST design of the MeetupPass API, accuracy of the OpenAPI schema, and whether the tests can prove the schema is accurate. Every finding was reproduced against the running code before it was fixed. Every fix has a test that fails if the fix is reverted.

## Method

1. Read every view, serializer, exception and pagination class.
2. Probe the API with requests the happy path never sends: malformed JSON, form bodies, JSON arrays, overlong headers, boundary lengths, a bad cursor, a wrong method, a wrong `Accept`, and an unknown URL. Compare each response with the schema.
3. Fix the code or the schema, whichever was wrong.
4. Make the tests check the contract on every response rather than on a hand-picked few.
5. Mutation-test: re-introduce each defect and confirm a test fails.

## Findings

| # | Finding | Severity | Fix | Guarded by |
|---|---|---|---|---|
| 1 | `attendee_email` of 255-320 characters passed validation (`EmailValidator` allows 320) but overflowed the `varchar(254)` column. PostgreSQL raised `DataError`, so the API returned **500**. SQLite stored it silently, which hid the bug from local tests. | Bug | Serializer limits are read from the model columns. | `test_email_longer_than_column_is_rejected_before_the_database`, `InputLimitsMatchModelTests` |
| 2 | A malformed `?cursor=` returned **404 `not_found`**. This was undocumented, and 404 is the wrong status: the collection exists and the query parameter is bad. | Schema lied / HTTP semantics | `EventCursorPagination.decode_cursor` raises `400 invalid_cursor`, which is documented. | `test_malformed_cursor_returns_400` |
| 3 | Malformed JSON (**400 `parse_error`**) and non-JSON bodies (**415 `unsupported_media_type`**) were undocumented on the registration endpoint. | Schema lied | Both documented with examples. | `test_malformed_json_returns_parse_error`, `test_non_json_body_returns_415` |
| 4 | An overlong `Idempotency-Key` returned `missing_idempotency_key`, but the key was present. | Misleading contract | New `invalid_idempotency_key`. The 255 limit is shared with the column and the schema (`maxLength`). | `test_idempotency_key_length_boundary`, `test_idempotency_key_limit_matches_column` |
| 5 | One condition had two codes: an unpublished or unknown event gave `not_found` on detail and `event_not_found` on registration. | Inconsistency | Detail raises `EventNotFound`. | `test_unpublished_event_returns_event_not_found`, `test_unknown_slug_returns_event_not_found` |
| 6 | `POST /events/{slug}/register/` put a verb in the URL. | REST | Renamed to `POST /events/{slug}/registrations/`: creating a member of the event's registrations sub-collection. **Breaking change** (pre-release). | `test_paths_are_nouns_without_verbs` |
| 7 | The `page_size` bounds and behaviour, and the `X-Request-ID` header, existed only in prose. | Under-documented | `page_size` documents `minimum`, `maximum` and `default`, and states the capping rule. `X-Request-ID` is on every operation via `meetuppass.openapi.AutoSchema`: an optional request header with the middleware's exact pattern, and a required response header. | `PageSizeTests`, `test_every_operation_documents_request_id_both_ways` |
| 8 | Operation IDs were derived from URLs, so a URL change would silently rename generated client methods. | Stability | Explicit `events_list`, `events_retrieve`, `registrations_create`. | `test_operation_ids_are_explicit_and_stable` |
| 9 | Tests checked chosen responses only. Nothing proved that every response matched the schema, or that every documented response could happen. | Test gap | Contract client and reachability test (below). | `test_contract_client.py`, `DocumentedResponsesAreReachableTests` |
| 10 | Behaviour stated in the schema description had no tests: email lower-casing, whitespace-trimmed keys, list ordering, `page_size` fallback. | Untested claim | Tests added for each claim. | `test_email_is_normalised_to_lower_case`, `test_idempotency_key_whitespace_is_ignored`, `test_list_is_ordered_by_start_time`, `test_invalid_page_size_uses_default` |

## Zero-trust contract testing

The schema is generated from code, but generation can still be wrong. The generator cannot see an exception raised deep in a call path or a framework default response. So the suite trusts neither the schema nor the code, and checks each against the other.

**Every response the suite produces matches the schema.** `meetuppass/testing/openapi.py` provides `APIContractTestCase`, a `django.test.TestCase` whose `client_class` is `OpenAPIContractClient`. Each response to a documented operation is checked for:

- a documented status code;
- a documented `Content-Type`;
- a body valid against a *strict* draft-7 conversion of the OpenAPI schema. `nullable` is translated, and objects reject undeclared properties. `uuid`, `email`, `date-time` and `uri` formats are enforced, the last two with standard-library checkers;
- an `error.code` documented for that status;
- the required `X-Request-ID` response header.

Responses to undocumented paths or methods (`/healthz/`, 405) are outside the contract and pass through. `ProtocolErrorTests` covers those separately with Django's plain client.

**Every documented response is reachable.** The contract client records each `(operation, status, error code)` it sees. `DocumentedResponsesAreReachableTests` sends one request per documented response and asserts that the observed set equals the documented set.

**The surface is pinned.** Because the schema follows the serializers, a field added there would be "documented" automatically. `test_public_response_fields_are_exactly` makes that a reviewed change.

**The checker is tested.** `test_contract_client.py` feeds `validate_response` a crafted response for each rule and asserts a `ContractViolation`: an undocumented status, an extra field, a missing field, a bad enum, a wrong type, an unexpected null, bad uuid, date-time and uri formats, an unknown or misplaced error code, a missing header, and a wrong content type. This caught a real gap during the review: draft 7's format checker silently ignores `uuid` and `date-time`.

### Mutation results

Each defect below was injected into the fixed code and the full suite was run.

| Injected defect | Caught by |
|---|---|
| Return an extra field from the view, bypassing the serializer | contract client (9 tests) |
| Add `idempotency_key` to the response serializer | public-field snapshot |
| Remove the email length limit | boundary test, limits-match-model test; on PostgreSQL the 500 is reproduced |
| Forget to document 415 | contract client, reachability test |
| Document an error code the API never returns | reachability test |
| Revert detail 404 to DRF's `not_found` | contract client, detail tests |
| Revert the malformed cursor to DRF's 404 | contract client, pagination test |

## Decisions recorded

- **No `Location` header on `201`.** RFC 9110 uses `Location` to identify a created resource. Registrations have no read endpoint on purpose: the API is anonymous, and a `GET /registrations/{id}/` would expose attendee emails to anyone holding the ID. The created resource is returned in the body, and the operation description says so.
- **405 and 406 are stated once, not per operation.** Every DRF endpoint can return them. They are described in the schema's top-level description and tested in `ProtocolErrorTests`.
- **`page_size` above 100 is capped, not rejected.** This is DRF's behaviour, and the parameter description says so. `maximum: 100` documents the effective range.
- **Replay compares the email only.** A replay with the same key and email but a different name returns the original registration unchanged. The `Idempotency-Key` description defines a replay by key and email.
- **URLs end with a slash.** A GET without one is redirected with 301 (`APPEND_SLASH`). Clients should use the documented URLs.

## Verification

- SQLite: `DJANGO_DEBUG=1 python manage.py test`: 80 tests, 1 skipped (the PostgreSQL-only concurrency test).
- PostgreSQL in production mode: `docker compose run --rm web python manage.py test`: 80 tests, all pass.
- `python manage.py spectacular --validate --fail-on-warn`: no warnings or errors.
