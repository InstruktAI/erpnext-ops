---
visibility: internal
date: 2026-12-27
number: 6
description: Use requests and tenacity directly against Google Calendar v3 and OAuth 2.0 HTTPS endpoints instead of google-api-python-client to enforce strict redirect, ETag precondition, status differentiation, and minimal pinned wheelhouse guarantees.
---

# Direct Google REST Adapter Over Discovery Client — ADR

## Status

Superseded by ADR-0007

## Context

The external ERPNext calendar publisher (`apps/calendar_publisher/`) calls a small, stable
surface of Google OAuth 2.0 and Google Calendar API v3 endpoints: token exchange/refresh,
OIDC userinfo, token revocation, calendar metadata/list/create, paginated ACL list/insert/delete,
CalendarList subscription, and paginated event list/get/insert/update/delete.

The publisher also has hard security, correctness, and packaging invariants:

- **Strict origin and redirect confinement:** Every credential-bearing request must target an
  allowlisted Google HTTPS origin (or loopback emulator) with HTTP redirects disabled
  (`allow_redirects=False`) so bearer tokens and refresh credentials cannot follow redirects
  off-origin.
- **Explicit HTTP precondition and status semantics:** Conditional updates and deletes require
  explicit `If-Match` ETag headers; HTTP `412` (precondition failed), `409` (deterministic ID
  conflict/tombstone), `404` (missing resource vs lost calendar access), `403` quota reasons
  (`rateLimitExceeded`, `userRateLimitExceeded`, `quotaExceeded`, `dailyLimitExceeded`), and
  HTTP `200`-only OAuth revocation confirmation must be handled explicitly without silent
  coercion.
- **Minimal hash-pinned offline wheelhouse:** Guest deployments install the package offline
  with `pip install --no-index --require-hashes --only-binary=:all:`, so every transitive
  dependency must be pinned, hashed, and audited.

## Decision

Implement the Google OAuth 2.0 and Google Calendar v3 runtime and administrative adapters
directly on `requests` (`==2.34.2`) and `tenacity` (`==9.2.1`) rather than adopting
`google-api-python-client` and `google-auth-oauthlib`.

- Retries and exponential-jitter backoff use `tenacity.Retrying` with an injectable sleeper
  for deterministic tests, classifying `429`, `5xx`, network errors, and Google `403` quota
  reasons as retryable `TransientOperationError`.
- Each client (`ErpNextSourceClient`, `OfflineTokenManager`, `GoogleCalendarRuntimeAdapter`,
  `GoogleCalendarAdminClient`) tracks its own `api_calls` counter so quota usage is
  attributable per caller (`source`, `oauth`, `calendar`, `admin`).

## Alternatives Considered

- **`google-api-python-client` + `google-auth-oauthlib`:** Uses `httplib2` and runtime
  Discovery document generation, which obscures raw `If-Match` headers and redirect control
  behind wrapper interceptors, wraps revocation and status handling unevenly across endpoints,
  and expands the offline pinned wheelhouse closure significantly (adding `httplib2`,
  `uritemplate`, `google-auth`, `google-auth-httplib2`, `google-api-core`, `protobuf`, and
  their transitive dependencies) for fewer than ten stable REST paths.

## Consequences

- **Positive:** Complete, auditable control over TLS, origin allowlists, `allow_redirects=False`,
  `If-Match` ETags, exact HTTP status/quota classification, and per-caller call accounting
  with a minimal pinned wheelhouse closure (`requests`, `tenacity`, `cryptography`, and their
  small transitive set).
- **Trade-off:** We own the typed JSON parsing and pagination loops for the ten Google REST
  endpoints we call and must keep them aligned with Google Calendar API v3 documentation.

## See Also

- [project/erpnext-ops/design/architecture/calendar-publisher](../design/architecture/calendar-publisher.md)
- [project/erpnext-ops/spec/domain/calendar-publisher](../spec/domain/calendar-publisher.md)
