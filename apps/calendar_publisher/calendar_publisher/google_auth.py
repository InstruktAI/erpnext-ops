"""Google OAuth 2.0 PKCE helper, offline token refresh, atomic write-back, and revocation built on google-auth and google-auth-oauthlib."""

import hmac
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import google.auth.exceptions
import google.auth.transport.requests
import httplib2
import oauthlib.oauth2
import requests
import requests_oauthlib
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow

from calendar_publisher.crypto import (
    EnvelopeContext,
    atomic_write_private_file,
    decrypt_grant_envelope,
    encrypt_grant_envelope,
)
from calendar_publisher.models import (
    PACKAGE_NAME,
    AuthHealth,
    AuthorizationError,
    ConfigValidationError,
    GoogleEndpointRole,
    PermissionCheckError,
    TransientOperationError,
    validate_google_origin,
)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_OPENID_SCOPE = "openid"
GOOGLE_EMAIL_SCOPE = "email"
GOOGLE_RUNTIME_OWNED_SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"
GOOGLE_RUNTIME_ADOPTED_SCOPE = "https://www.googleapis.com/auth/calendar.events"
GOOGLE_RUNTIME_ACL_READ_SCOPE = "https://www.googleapis.com/auth/calendar.acls.readonly"
GOOGLE_RUNTIME_CALENDAR_READ_SCOPE = "https://www.googleapis.com/auth/calendar.calendars.readonly"
GOOGLE_ADMIN_CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar"
GOOGLE_CALENDARLIST_SCOPE = "https://www.googleapis.com/auth/calendar.calendarlist"
GOOGLE_EVENTS_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"

FORBIDDEN_RUNTIME_SCOPES = frozenset(
    {
        GOOGLE_ADMIN_CALENDAR_SCOPE,
        "https://www.googleapis.com/auth/calendar.acls",
        "https://www.googleapis.com/auth/calendar.calendars",
    }
)


@dataclass(frozen=True)
class PkceChallenge:
    """PKCE S256 verifier, challenge, and state token produced by google-auth-oauthlib Flow."""

    code_verifier: str
    code_challenge: str
    state: str


@dataclass(frozen=True)
class OAuthGrant:
    """Offline OAuth 2.0 grant material for a single dedicated Google account."""

    client_id: str
    client_secret: str
    refresh_token: str
    account_email: str
    account_subject: str
    scopes: tuple[str, ...]
    token_uri: str

    def to_payload(self) -> dict[str, object]:
        # Access tokens remain transient; only offline refresh grant metadata persists.
        return {
            "account_email": self.account_email.lower(),
            "account_subject": self.account_subject,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": self.refresh_token,
            "scopes": list(self.scopes),
            "token_uri": self.token_uri,
        }


class _NoRedirectSession(requests.Session):
    """requests.Session subclass enforcing allow_redirects=False and per-call request accounting."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 15.0,
        ca_cert_path: str | None = None,
        on_request: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._default_timeout = timeout_seconds
        self._on_request = on_request
        if ca_cert_path:
            self.verify = ca_cert_path

    def request(self, method: str | bytes, url: str | bytes, *args: Any, **kwargs: Any) -> requests.Response:
        kwargs["allow_redirects"] = False
        kwargs.setdefault("timeout", self._default_timeout)
        if self._on_request is not None:
            self._on_request()
        resp = super().request(method, url, *args, **kwargs)
        if 300 <= resp.status_code < 400:
            raise AuthorizationError("Google OAuth endpoint unexpectedly redirected credential-bearing request")
        return resp


if TYPE_CHECKING:

    class _BaseOAuth2Session(requests.Session):
        def __init__(self, *args: Any, **kwargs: Any) -> None: ...
else:
    _BaseOAuth2Session = requests_oauthlib.OAuth2Session


class _NoRedirectOAuth2Session(_BaseOAuth2Session):
    """OAuth2Session enforcing allow_redirects=False at transport level without mutating process environment."""

    def __init__(
        self,
        *args: Any,
        timeout_seconds: float = 15.0,
        ca_cert_path: str | None = None,
        on_request: Callable[[], None] | None = None,
        allow_synthetic_loopback: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._default_timeout = timeout_seconds
        self._on_request = on_request
        self._allow_synthetic_loopback = allow_synthetic_loopback
        if ca_cert_path:
            self.verify = ca_cert_path

    def request(self, method: str | bytes, url: str | bytes, *args: Any, **kwargs: Any) -> requests.Response:
        kwargs["allow_redirects"] = False
        kwargs.setdefault("timeout", self._default_timeout)
        if self._on_request is not None:
            self._on_request()
        if self._allow_synthetic_loopback and isinstance(url, str):
            parsed = urlsplit(url)
            if parsed.scheme == "https" and (parsed.hostname or "").lower() in {"127.0.0.1", "localhost"}:
                loopback_http = "http://" + url.removeprefix("https://")
                resp = requests.Session.request(self, method, loopback_http, *args, **kwargs)
            else:
                resp = super().request(method, url, *args, **kwargs)
        else:
            resp = super().request(method, url, *args, **kwargs)
        if 300 <= resp.status_code < 400:
            raise AuthorizationError("Google OAuth endpoint unexpectedly redirected credential-bearing request")
        return resp


def _normalize_scope_name(scope: str) -> str:
    cleaned = scope.strip()
    if cleaned == "https://www.googleapis.com/auth/userinfo.email":
        return GOOGLE_EMAIL_SCOPE
    return cleaned


def _extract_granted_scopes(token_body: Mapping[str, object]) -> tuple[str, ...]:
    raw_scope = token_body.get("scope")
    if isinstance(raw_scope, str) and raw_scope.strip():
        return tuple(s.strip() for s in raw_scope.split() if s.strip())
    if isinstance(raw_scope, list) and all(isinstance(s, str) and s.strip() for s in raw_scope):
        return tuple(s.strip() for s in raw_scope)
    raise AuthorizationError("OAuth exchange did not return explicit granted scopes")


def build_authorization_request(
    *,
    client_id: str,
    redirect_uri: str,
    scopes: tuple[str, ...],
    login_hint: str | None = None,
    auth_endpoint: str = GOOGLE_AUTH_URL,
    token_endpoint: str = GOOGLE_TOKEN_URL,
    allow_synthetic_loopback: bool = False,
) -> tuple[str, PkceChallenge]:
    """Build an offline Google OAuth 2.0 PKCE S256 authorization URL via google-auth-oauthlib Flow."""
    validated_auth = validate_google_origin(
        auth_endpoint,
        role=GoogleEndpointRole.OAUTH_AUTH,
        label="auth_endpoint",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    validated_token = validate_google_origin(
        token_endpoint,
        role=GoogleEndpointRole.OAUTH_TOKEN,
        label="token_endpoint",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    if not redirect_uri.startswith(("http://127.0.0.1:", "http://localhost:", "https://")):
        raise ConfigValidationError("OAuth redirect_uri must use loopback HTTP or HTTPS")

    scope_list = list(dict.fromkeys([GOOGLE_OPENID_SCOPE, GOOGLE_EMAIL_SCOPE, *scopes]))
    flow = Flow.from_client_config(
        {
            "installed": {
                "client_id": client_id,
                "client_secret": "not-used-during-authorize-url",
                "auth_uri": validated_auth,
                "token_uri": validated_token,
            }
        },
        scopes=scope_list,
        redirect_uri=redirect_uri,
        autogenerate_code_verifier=True,
    )
    auth_kwargs: dict[str, object] = {
        "access_type": "offline",
        "prompt": "consent",
    }
    if login_hint:
        auth_kwargs["login_hint"] = login_hint
    auth_url, state = flow.authorization_url(**auth_kwargs)
    qs = parse_qs(urlsplit(str(auth_url)).query)
    challenge_vals = qs.get("code_challenge", [])
    verifier = str(flow.code_verifier or "")
    if not verifier or not challenge_vals or not str(state):
        raise ConfigValidationError("google-auth-oauthlib did not produce PKCE verifier/challenge/state")
    return str(auth_url), PkceChallenge(
        code_verifier=verifier,
        code_challenge=challenge_vals[0],
        state=str(state),
    )


def parse_oauth_grant(
    raw: Mapping[str, object],
    *,
    expected_account: str,
    expected_token_uri: str,
    require_runtime_scopes: bool = False,
    allow_synthetic_loopback: bool = False,
) -> OAuthGrant:
    """Validate and parse an OAuthGrant mapping against expected account, approved token origin, and scope rules."""
    client_id = str(raw.get("client_id") or "").strip()
    client_secret = str(raw.get("client_secret") or "").strip()
    refresh_token = str(raw.get("refresh_token") or "").strip()
    account_email = str(raw.get("account_email") or "").strip().lower()
    account_subject = str(raw.get("account_subject") or "").strip()
    raw_token_uri = str(raw.get("token_uri") or expected_token_uri).strip()
    validated_token_uri = validate_google_origin(
        raw_token_uri,
        role=GoogleEndpointRole.OAUTH_TOKEN,
        label="grant.token_uri",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    expected_validated_uri = validate_google_origin(
        expected_token_uri,
        role=GoogleEndpointRole.OAUTH_TOKEN,
        label="google_oauth_token_url",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    if validated_token_uri != expected_validated_uri:
        raise AuthorizationError("OAuth grant token_uri does not match configured Google OAuth token endpoint")

    raw_scopes = raw.get("scopes", [])
    if (
        not isinstance(raw_scopes, list)
        or not raw_scopes
        or not all(isinstance(s, str) and s.strip() for s in raw_scopes)
    ):
        raise AuthorizationError("OAuth grant scopes must be a non-empty list of strings")
    scopes = tuple(s.strip() for s in raw_scopes)

    if not client_id or not client_secret or not refresh_token:
        raise AuthorizationError("OAuth grant is missing client credentials or offline refresh token")
    if not account_email or not account_subject:
        raise AuthorizationError("OAuth grant is missing verified Google account identity")
    if account_email != expected_account.lower():
        raise AuthorizationError("OAuth grant account identity does not match expected dedicated Google account")
    if require_runtime_scopes:
        forbidden = set(scopes) & FORBIDDEN_RUNTIME_SCOPES
        if forbidden:
            raise PermissionCheckError(
                "runtime publisher OAuth grant must not hold administrative Google Calendar scopes"
            )
    return OAuthGrant(
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
        account_email=account_email,
        account_subject=account_subject,
        scopes=scopes,
        token_uri=validated_token_uri,
    )


def load_oauth_grant_file(
    path: Path,
    *,
    company_key: str,
    expected_account: str,
    expected_token_uri: str,
    envelope_key: bytes | None = None,
    require_encrypted: bool = False,
    require_runtime_scopes: bool = False,
    allow_synthetic_loopback: bool = False,
    app_id: str = PACKAGE_NAME,
) -> tuple[OAuthGrant, bool]:
    """Load an OAuth grant from a protected host tmpfs slot or AES-GCM encrypted envelope."""
    try:
        raw_obj: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AuthorizationError("unable to read Google OAuth grant slot") from exc
    if not isinstance(raw_obj, Mapping):
        raise AuthorizationError("Google OAuth grant slot must be a JSON object")

    if raw_obj.get("encrypted_envelope") is True:
        if envelope_key is None:
            raise AuthorizationError("encrypted Google OAuth grant requires separate decryption key")
        client_id = str(raw_obj.get("client_id") or "").strip()
        context = EnvelopeContext(
            company_key=company_key,
            app_id=app_id,
            account_id=expected_account.lower(),
            client_id=client_id,
        )
        decrypted = decrypt_grant_envelope(raw_obj, key=envelope_key, expected_context=context)
        return (
            parse_oauth_grant(
                decrypted,
                expected_account=expected_account,
                expected_token_uri=expected_token_uri,
                require_runtime_scopes=require_runtime_scopes,
                allow_synthetic_loopback=allow_synthetic_loopback,
            ),
            True,
        )

    if require_encrypted:
        raise AuthorizationError("plaintext OAuth grant is forbidden outside protected guest tmpfs custody")

    return (
        parse_oauth_grant(
            raw_obj,
            expected_account=expected_account,
            expected_token_uri=expected_token_uri,
            require_runtime_scopes=require_runtime_scopes,
            allow_synthetic_loopback=allow_synthetic_loopback,
        ),
        False,
    )


def persist_oauth_grant_file(
    grant: OAuthGrant,
    *,
    target_path: Path,
    company_key: str,
    encrypted: bool,
    envelope_key: bytes | None = None,
    app_id: str = PACKAGE_NAME,
) -> None:
    """Atomically persist an updated offline OAuth grant (tmpfs update slot or AES-GCM encrypted envelope)."""
    payload: dict[str, object]
    if encrypted:
        if envelope_key is None:
            raise AuthorizationError("cannot persist encrypted grant without encryption key")
        context = EnvelopeContext(
            company_key=company_key,
            app_id=app_id,
            account_id=grant.account_email,
            client_id=grant.client_id,
        )
        payload = encrypt_grant_envelope(grant.to_payload(), key=envelope_key, context=context)
    else:
        payload = grant.to_payload()
    encoded = (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode("utf-8")
    atomic_write_private_file(target_path, encoded)


def exchange_authorization_code(
    *,
    token_url: str,
    userinfo_url: str,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    code_verifier: str,
    expected_state: str,
    received_state: str,
    expected_account: str,
    scopes: tuple[str, ...] = (GOOGLE_OPENID_SCOPE, GOOGLE_EMAIL_SCOPE),
    timeout_seconds: float = 15.0,
    ca_cert_path: str | None = None,
    allow_synthetic_loopback: bool = False,
    on_call: Callable[[], None] | None = None,
) -> tuple[OAuthGrant, int]:
    """Exchange PKCE code via google-auth-oauthlib Flow after state verification and verify email/sub identity."""
    validated_token_url = validate_google_origin(
        token_url,
        role=GoogleEndpointRole.OAUTH_TOKEN,
        label="token_url",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    validated_userinfo_url = validate_google_origin(
        userinfo_url,
        role=GoogleEndpointRole.OIDC_USERINFO,
        label="userinfo_url",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    if not expected_state or not hmac.compare_digest(expected_state, received_state):
        raise AuthorizationError("OAuth callback state mismatch")

    oauth_calls = 0

    def _count_call() -> None:
        nonlocal oauth_calls
        oauth_calls += 1
        if on_call is not None:
            on_call()

    # When synthetic loopback HTTP is explicitly enabled, present an https:// loopback URL to
    # OAuth2Session.fetch_token so oauthlib's secure-transport guard remains intact without
    # mutating process-wide os.environ, and rewrite strictly inside _NoRedirectOAuth2Session.request().
    flow_token_url = validated_token_url
    if allow_synthetic_loopback and validated_token_url.startswith(("http://127.0.0.1:", "http://localhost:")):
        flow_token_url = "https://" + validated_token_url.removeprefix("http://")

    client_config: dict[str, dict[str, object]] = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": GOOGLE_AUTH_URL,
            "token_uri": flow_token_url,
        }
    }
    oauth_session = _NoRedirectOAuth2Session(
        client_id=client_id,
        scope=list(scopes),
        redirect_uri=redirect_uri,
        timeout_seconds=timeout_seconds,
        ca_cert_path=ca_cert_path,
        on_request=_count_call,
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    flow = Flow(
        oauth_session,
        client_type="installed",
        client_config=client_config,
        redirect_uri=redirect_uri,
        code_verifier=code_verifier,
        autogenerate_code_verifier=False,
    )

    info_session = _NoRedirectSession(
        timeout_seconds=timeout_seconds,
        ca_cert_path=ca_cert_path,
        on_request=_count_call,
    )
    try:
        try:
            token_body: object = flow.fetch_token(
                code=code,
                include_client_id=True,
                timeout=timeout_seconds,
            )
        except Warning as scope_warning:
            # Google granular consent can return differently ordered or reduced scope sets;
            # OAuthLib raises Warning with the parsed token attached. Inspect and enforce
            # required scopes explicitly below rather than mutating OAUTHLIB_RELAX_TOKEN_SCOPE.
            recovered = getattr(scope_warning, "token", None)
            if not isinstance(recovered, Mapping):
                raise PermissionCheckError(
                    "OAuth provider altered granted scopes and did not return verifiable token parameters"
                ) from scope_warning
            token_body = recovered
        except oauthlib.oauth2.OAuth2Error as exc:
            raise AuthorizationError("OAuth authorization code exchange rejected by provider") from exc

        if not isinstance(token_body, Mapping):
            raise AuthorizationError("OAuth token response must be a JSON object")
        access_token = str(token_body.get("access_token") or "").strip()
        refresh_token = str(token_body.get("refresh_token") or "").strip()
        granted_scopes = _extract_granted_scopes(token_body)
        if not access_token or not refresh_token or not granted_scopes:
            raise AuthorizationError("OAuth exchange did not return an offline refresh_token and scopes")

        required_norm = {_normalize_scope_name(s) for s in scopes}
        granted_norm = {_normalize_scope_name(s) for s in granted_scopes}
        if not required_norm.issubset(granted_norm):
            raise PermissionCheckError("OAuth grant is missing required permissions (partial or declined consent)")
        if not (required_norm & FORBIDDEN_RUNTIME_SCOPES) and (granted_norm & FORBIDDEN_RUNTIME_SCOPES):
            raise PermissionCheckError("OAuth grant unexpectedly includes administrative calendar scopes")

        info_resp = info_session.get(
            validated_userinfo_url,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if info_resp.status_code != 200:
            raise AuthorizationError(f"Google account identity verification failed (HTTP {info_resp.status_code})")
        try:
            info_body: object = info_resp.json()
        except ValueError as exc:
            raise TransientOperationError("Google userinfo endpoint returned non-JSON response") from exc
        if not isinstance(info_body, Mapping):
            raise AuthorizationError("Google userinfo response must be a JSON object")
        email = str(info_body.get("email") or "").strip().lower()
        subject = str(info_body.get("sub") or "").strip()
        email_verified = info_body.get("email_verified", False)
        if not email or not subject or email_verified is not True:
            raise AuthorizationError("Google account identity response is incomplete or unverified")
        if email != expected_account.lower():
            raise AuthorizationError("Authorized Google account does not match configured company operational account")
        return (
            OAuthGrant(
                client_id=client_id,
                client_secret=client_secret,
                refresh_token=refresh_token,
                account_email=email,
                account_subject=subject,
                scopes=granted_scopes,
                token_uri=validated_token_url,
            ),
            oauth_calls,
        )
    except (AuthorizationError, PermissionCheckError, TransientOperationError):
        raise
    except requests.RequestException as exc:
        raise TransientOperationError("Google OAuth endpoint unreachable during authorization exchange") from exc
    except ValueError as exc:
        raise AuthorizationError("OAuth authorization code exchange rejected") from exc
    finally:
        flow.oauth2session.close()
        info_session.close()


def revoke_oauth_token(
    *,
    revoke_url: str,
    token: str,
    timeout_seconds: float = 15.0,
    ca_cert_path: str | None = None,
    allow_synthetic_loopback: bool = False,
    on_call: Callable[[], None] | None = None,
) -> int:
    """Revoke a Google OAuth refresh token; only HTTP 200 confirms revocation. Returns OAuth call count."""
    validated_url = validate_google_origin(
        revoke_url,
        role=GoogleEndpointRole.OAUTH_REVOKE,
        label="revoke_url",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    calls = 0

    def _inc() -> None:
        nonlocal calls
        calls += 1
        if on_call is not None:
            on_call()

    session = _NoRedirectSession(timeout_seconds=timeout_seconds, ca_cert_path=ca_cert_path, on_request=_inc)
    try:
        resp = session.post(validated_url, data={"token": token})
        if resp.status_code == 200:
            return calls
        if resp.status_code == 400:
            raise AuthorizationError("Google OAuth revocation rejected token (HTTP 400); revocation unconfirmed")
        raise TransientOperationError(f"Google OAuth revocation returned HTTP {resp.status_code}")
    except requests.RequestException as exc:
        raise TransientOperationError("Google OAuth revocation endpoint unreachable") from exc
    finally:
        session.close()


class AuthorizedCountingHttp:
    """httplib2-compatible transport wrapping OfflineTokenManager with allow_redirects=False and per-caller counts."""

    def __init__(
        self,
        token_manager: "OfflineTokenManager",
        *,
        timeout_seconds: float = 15.0,
        ca_cert_path: str | None = None,
        on_request: Callable[[], None] | None = None,
    ) -> None:
        self._tokens = token_manager
        self._http = httplib2.Http(timeout=timeout_seconds, ca_certs=ca_cert_path)
        self._http.follow_redirects = False
        self._on_request = on_request

    def close(self) -> None:
        self._http.close()

    def request(
        self,
        uri: str,
        method: str = "GET",
        body: object = None,
        headers: dict[str, str] | None = None,
        redirections: int = 0,
        connection_type: object = None,
    ) -> tuple[Any, bytes]:
        _ = redirections
        req_headers = dict(headers) if headers is not None else {}
        token = self._tokens.get_access_token()
        req_headers["Authorization"] = f"Bearer {token}"
        if self._on_request is not None:
            self._on_request()
        resp, content = self._http.request(
            uri,
            method=method,
            body=body,
            headers=req_headers,
            redirections=0,
            connection_type=connection_type,
        )
        if resp.status == 401:
            token = self._tokens.get_access_token(force_refresh=True)
            req_headers["Authorization"] = f"Bearer {token}"
            if self._on_request is not None:
                self._on_request()
            resp, content = self._http.request(
                uri,
                method=method,
                body=body,
                headers=req_headers,
                redirections=0,
                connection_type=connection_type,
            )
        return resp, content


class OfflineTokenManager:
    """Runtime Google OAuth token manager built on google.oauth2.credentials.Credentials with fail-closed rotation write-back."""

    def __init__(
        self,
        grant: OAuthGrant,
        *,
        company_key: str,
        update_write_path: Path | None,
        encrypt_on_write: bool = False,
        envelope_key: bytes | None = None,
        timeout_seconds: float = 15.0,
        ca_cert_path: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._grant = grant
        self._company_key = company_key
        self._update_write_path = update_write_path
        self._encrypt_on_write = encrypt_on_write
        self._envelope_key = envelope_key
        self._timeout = timeout_seconds
        self._ca_cert_path = ca_cert_path
        self._now = now_fn or (lambda: datetime.now(UTC))
        self.api_calls = 0
        self._session = _NoRedirectSession(
            timeout_seconds=timeout_seconds,
            ca_cert_path=ca_cert_path,
            on_request=self._record_oauth_call,
        )
        self._access_token: str | None = None
        self._expires_at: datetime | None = None
        self._refresh_count = 0
        self._transient_refresh_failed = False
        self.auth_health = AuthHealth.UNKNOWN

    def _record_oauth_call(self) -> None:
        self.api_calls += 1

    @property
    def grant(self) -> OAuthGrant:
        return self._grant

    def close(self) -> None:
        self._session.close()

    def build_authorized_http(self, *, on_request: Callable[[], None] | None = None) -> AuthorizedCountingHttp:
        """Create an authorized httplib2 transport for google-api-python-client with redirects disabled."""
        return AuthorizedCountingHttp(
            self,
            timeout_seconds=self._timeout,
            ca_cert_path=self._ca_cert_path,
            on_request=on_request,
        )

    def get_access_token(self, *, force_refresh: bool = False) -> str:
        """Return a valid transient access token via google-auth, persisting rotated refresh tokens BEFORE caching."""
        now = self._now()
        if (
            not force_refresh
            and self._access_token is not None
            and self._expires_at is not None
            and now < self._expires_at - timedelta(seconds=30)
        ):
            return self._access_token

        if self._transient_refresh_failed:
            raise TransientOperationError("Google OAuth token endpoint unavailable during this invocation")

        if self._refresh_count >= 1:
            self.auth_health = AuthHealth.REVOKED
            raise AuthorizationError("Google OAuth access token rejected after single permitted refresh")

        self._refresh_count += 1
        creds = Credentials(
            token=None,
            refresh_token=self._grant.refresh_token,
            token_uri=self._grant.token_uri,
            client_id=self._grant.client_id,
            client_secret=self._grant.client_secret,
            scopes=list(self._grant.scopes),
        )
        request_adapter = google.auth.transport.requests.Request(session=self._session)
        try:
            creds.refresh(request_adapter)
        except AuthorizationError:
            self.auth_health = AuthHealth.REVOKED
            raise
        except google.auth.exceptions.RefreshError as exc:
            msg = str(exc).lower()
            is_retryable = bool(getattr(exc, "retryable", False)) or any(
                token in msg
                for token in (
                    "server_error",
                    "internal_failure",
                    "temporarily_unavailable",
                    "500",
                    "502",
                    "503",
                    "504",
                    "429",
                )
            )
            if is_retryable:
                self._transient_refresh_failed = True
                raise TransientOperationError("Google OAuth token endpoint transient error") from exc
            self.auth_health = AuthHealth.REVOKED
            raise AuthorizationError("Google OAuth refresh grant rejected or revoked") from exc
        except (google.auth.exceptions.TransportError, requests.RequestException) as exc:
            self._transient_refresh_failed = True
            raise TransientOperationError("Google OAuth token endpoint unreachable") from exc

        access_token = str(creds.token or "").strip()
        if not access_token:
            self.auth_health = AuthHealth.REVOKED
            raise AuthorizationError("Google OAuth refresh response missing access_token")

        new_refresh = str(creds.refresh_token or "").strip()
        if new_refresh and new_refresh != self._grant.refresh_token:
            # Persist rotated refresh token BEFORE caching access_token so a failed custody write aborts immediately.
            if self._update_write_path is None:
                raise AuthorizationError("rotated Google OAuth refresh token could not be persisted: no writable slot")
            rotated_grant = OAuthGrant(
                client_id=self._grant.client_id,
                client_secret=self._grant.client_secret,
                refresh_token=new_refresh,
                account_email=self._grant.account_email,
                account_subject=self._grant.account_subject,
                scopes=self._grant.scopes,
                token_uri=self._grant.token_uri,
            )
            persist_oauth_grant_file(
                rotated_grant,
                target_path=self._update_write_path,
                company_key=self._company_key,
                encrypted=self._encrypt_on_write,
                envelope_key=self._envelope_key,
            )
            self._grant = rotated_grant
            self.auth_health = AuthHealth.REFRESHED
        else:
            self.auth_health = AuthHealth.HEALTHY

        self._access_token = access_token
        self._expires_at = now + timedelta(seconds=3600)
        return access_token
