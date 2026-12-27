---
visibility: internal
date: 2026-12-27
number: 7
description: Adopt official pinned Google Python SDKs (google-api-python-client with static_discovery, google-auth, and google-auth-oauthlib) over custom no-redirect transports, superseding ADR-0006.
---

# Official Google Python SDK for Calendar Publisher — ADR

## Context

ADR-0006 implemented Google Calendar v3 and OAuth 2.0 calls directly on `requests` out of
concern that `google-api-python-client` required live Discovery fetches and obscured HTTP
precondition headers, redirects, and error handling. Verification against the pinned upstream
libraries (`google-api-python-client==2.204.1`, `google-auth==2.63.7`,
`google-auth-oauthlib==1.6.0`) established that those assumptions do not hold:

- `googleapiclient.discovery.build("calendar", "v3", static_discovery=True, http=..., client_options=...)`
  uses bundled static discovery documents with zero runtime Discovery network calls.
- Custom `httplib2` and `OAuth2Session` transports enforce `follow_redirects=False` /
  `allow_redirects=False` directly at the transport layer and count every outbound API call.
- `HttpRequest.headers["If-Match"]` sets exact ETag preconditions, `HttpError` exposes raw
  HTTP status and Google error reasons, and `google.auth.exceptions.RefreshError.retryable`
  distinguishes retryable token-endpoint errors (`server_error`, `internal_failure`,
  `temporarily_unavailable`) from permanent revocations.
- The transitive dependency closure resolves cleanly under `uv.lock` and installs offline
  with `pip install --no-index --require-hashes --only-binary=:all:`.

## Decision

Supersede ADR-0006 and adopt the official pinned Google Python libraries for all Google OAuth
and Calendar v3 boundaries:

- **`google-auth`** (`google.oauth2.credentials.Credentials` + `google.auth.transport.requests.Request`)
  for offline access-token refresh over a no-redirect `requests.Session`.
- **`google-auth-oauthlib`** (`Flow` PKCE S256) over a no-redirect `OAuth2Session` subclass
  for administrative OAuth enrollment and code exchange, with explicit scope validation and
  typed handling of OAuthLib scope warnings and `OAuth2Error` refusals.
- **`google-api-python-client`** (`static_discovery=True`) over an authorized no-redirect
  `httplib2` transport for Calendar metadata, ACL, CalendarList, and Events operations,
  paired with `tenacity` for bounded exponential-jitter retries.

## Alternatives Considered

- **Retaining hand-rolled Google REST and OAuth clients (ADR-0006):** Duplicates maintained
  upstream OAuth PKCE, refresh error retryability, and Calendar v3 request serialization
  without an unbridgeable protocol or packaging gap.

## Consequences

- **Positive:** Anchors all Google protocol details (PKCE S256, OAuth refresh retryability,
  Calendar v3 static schemas, query flags such as `supportsAttachments` and
  `conferenceDataVersion`) in maintained upstream libraries while preserving strict origin
  binding, no-redirect transport confinement, `If-Match` preconditions, and per-caller
  `api_calls` visibility.
- **Trade-off:** The offline wheelhouse bundles the pinned Google SDK transitive closure,
  which must stay verified through `packaging` requirement/version/hash checks and offline
  wheelhouse installation acceptance tests.

## See Also

- [project/erpnext-ops/adr/0006-direct-google-rest-adapter-over-discovery-client](0006-direct-google-rest-adapter-over-discovery-client.md)
- [project/erpnext-ops/design/architecture/calendar-publisher](../design/architecture/calendar-publisher.md)
- [project/erpnext-ops/spec/domain/calendar-publisher](../spec/domain/calendar-publisher.md)
