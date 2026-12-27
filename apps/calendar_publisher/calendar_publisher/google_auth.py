"""Separate Google OAuth 2.0 PKCE loopback helper, offline token refresh, atomic write-back, and revocation."""

import base64
import hashlib
import hmac
import json
import os
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import requests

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
    PermissionCheckError,
    TransientOperationError,
    validate_google_origin,
)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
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
    """PKCE S256 verifier, challenge, and state token for desktop loopback OAuth."""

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


def generate_pkce_challenge() -> PkceChallenge:
    """Generate a RFC 7636 S256 PKCE verifier/challenge pair and CSRF state."""
    verifier = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii").rstrip("=")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(24)
    return PkceChallenge(code_verifier=verifier, code_challenge=challenge, state=state)


def build_authorization_url(
    *,
    client_id: str,
    redirect_uri: str,
    scopes: tuple[str, ...],
    pkce: PkceChallenge,
    login_hint: str | None = None,
    auth_endpoint: str = GOOGLE_AUTH_URL,
) -> str:
    """Build an offline Google OAuth 2.0 authorization URL with PKCE S256, openid+email identity scopes, and consent."""
    validated_endpoint = validate_google_origin(auth_endpoint, label="auth_endpoint")
    if not redirect_uri.startswith(("http://127.0.0.1:", "http://localhost:", "https://")):
        raise ConfigValidationError("OAuth redirect_uri must use loopback HTTP or HTTPS")
    scope_list = list(dict.fromkeys([GOOGLE_OPENID_SCOPE, GOOGLE_EMAIL_SCOPE, *scopes]))
    params: dict[str, str] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scope_list),
        "access_type": "offline",
        "prompt": "consent",
        "code_challenge": pkce.code_challenge,
        "code_challenge_method": "S256",
        "state": pkce.state,
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{validated_endpoint}?{urlencode(params)}"


def parse_oauth_grant(
    raw: Mapping[str, object],
    *,
    expected_account: str,
    expected_token_uri: str,
    require_runtime_scopes: bool = False,
) -> OAuthGrant:
    """Validate and parse an OAuthGrant mapping against expected account, approved token origin, and scope rules."""
    client_id = str(raw.get("client_id") or "").strip()
    client_secret = str(raw.get("client_secret") or "").strip()
    refresh_token = str(raw.get("refresh_token") or "").strip()
    account_email = str(raw.get("account_email") or "").strip().lower()
    account_subject = str(raw.get("account_subject") or "").strip()
    raw_token_uri = str(raw.get("token_uri") or expected_token_uri).strip()
    validated_token_uri = validate_google_origin(raw_token_uri, label="grant.token_uri")
    expected_validated_uri = validate_google_origin(expected_token_uri, label="google_oauth_token_url")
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
    timeout_seconds: float = 15.0,
    ca_cert_path: str | None = None,
) -> OAuthGrant:
    """Exchange a PKCE code after state verification, verify email/sub identity, and require explicit granted scopes."""
    validated_token_url = validate_google_origin(token_url, label="token_url")
    validated_userinfo_url = validate_google_origin(userinfo_url, label="userinfo_url")
    if not expected_state or not hmac.compare_digest(expected_state, received_state):
        raise AuthorizationError("OAuth callback state mismatch")

    session = requests.Session()
    if ca_cert_path:
        session.verify = ca_cert_path
    try:
        token_resp = session.post(
            validated_token_url,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": code_verifier,
            },
            timeout=timeout_seconds,
            allow_redirects=False,
        )
        if token_resp.status_code != 200:
            raise AuthorizationError(f"OAuth code exchange failed (HTTP {token_resp.status_code})")
        try:
            token_body: object = token_resp.json()
        except ValueError as exc:
            raise TransientOperationError("OAuth token endpoint returned non-JSON response") from exc
        if not isinstance(token_body, Mapping):
            raise AuthorizationError("OAuth token response must be a JSON object")
        access_token = str(token_body.get("access_token") or "").strip()
        refresh_token = str(token_body.get("refresh_token") or "").strip()
        raw_scope = str(token_body.get("scope") or "").strip()
        if not access_token or not refresh_token:
            raise AuthorizationError("OAuth exchange did not return an offline refresh_token")
        if not raw_scope:
            raise AuthorizationError("OAuth exchange did not return explicit granted scopes")
        granted_scopes = tuple(raw_scope.split())

        info_resp = session.get(
            validated_userinfo_url,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=timeout_seconds,
            allow_redirects=False,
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
        return OAuthGrant(
            client_id=client_id,
            client_secret=client_secret,
            refresh_token=refresh_token,
            account_email=email,
            account_subject=subject,
            scopes=granted_scopes,
            token_uri=validated_token_url,
        )
    except requests.RequestException as exc:
        raise TransientOperationError("Google OAuth endpoint unreachable during authorization exchange") from exc
    finally:
        session.close()


def revoke_oauth_token(
    *,
    revoke_url: str,
    token: str,
    timeout_seconds: float = 15.0,
    ca_cert_path: str | None = None,
) -> None:
    """Revoke a Google OAuth refresh token; only HTTP 200 confirms revocation."""
    validated_url = validate_google_origin(revoke_url, label="revoke_url")
    session = requests.Session()
    if ca_cert_path:
        session.verify = ca_cert_path
    try:
        resp = session.post(validated_url, data={"token": token}, timeout=timeout_seconds, allow_redirects=False)
        if resp.status_code == 200:
            return
        if resp.status_code == 400:
            raise AuthorizationError("Google OAuth revocation rejected token (HTTP 400); revocation unconfirmed")
        raise TransientOperationError(f"Google OAuth revocation returned HTTP {resp.status_code}")
    except requests.RequestException as exc:
        raise TransientOperationError("Google OAuth revocation endpoint unreachable") from exc
    finally:
        session.close()


class OfflineTokenManager:
    """Runtime Google OAuth token manager with single-refresh discipline and fail-closed rotated grant write-back."""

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
        self._now = now_fn or (lambda: datetime.now(UTC))
        self._session = requests.Session()
        if ca_cert_path:
            self._session.verify = ca_cert_path
        self._access_token: str | None = None
        self._expires_at: datetime | None = None
        self._refresh_count = 0
        self.auth_health = AuthHealth.UNKNOWN
        self.api_calls = 0

    @property
    def grant(self) -> OAuthGrant:
        return self._grant

    def close(self) -> None:
        self._session.close()

    def get_access_token(self, *, force_refresh: bool = False) -> str:
        """Return a valid transient access token, refreshing at most once per bounded run."""
        now = self._now()
        if (
            not force_refresh
            and self._access_token is not None
            and self._expires_at is not None
            and now < self._expires_at - timedelta(seconds=30)
        ):
            return self._access_token

        if self._refresh_count >= 1:
            self.auth_health = AuthHealth.REVOKED
            raise AuthorizationError("Google OAuth access token rejected after single permitted refresh")

        self._refresh_count += 1
        self.api_calls += 1
        try:
            resp = self._session.post(
                self._grant.token_uri,
                data={
                    "grant_type": "refresh_token",
                    "client_id": self._grant.client_id,
                    "client_secret": self._grant.client_secret,
                    "refresh_token": self._grant.refresh_token,
                },
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise TransientOperationError("Google OAuth token endpoint unreachable") from exc

        if 300 <= resp.status_code < 400:
            raise AuthorizationError("Google OAuth token endpoint unexpectedly redirected request")
        if resp.status_code in {400, 401, 403}:
            self.auth_health = AuthHealth.REVOKED
            raise AuthorizationError(f"Google OAuth refresh grant rejected or revoked (HTTP {resp.status_code})")
        if resp.status_code >= 500 or resp.status_code == 429:
            raise TransientOperationError(f"Google OAuth token endpoint transient error (HTTP {resp.status_code})")
        if resp.status_code != 200:
            raise AuthorizationError(f"Google OAuth token endpoint returned HTTP {resp.status_code}")

        try:
            body: object = resp.json()
        except ValueError as exc:
            raise TransientOperationError("Google OAuth token endpoint returned invalid JSON") from exc
        if not isinstance(body, Mapping):
            raise TransientOperationError("Google OAuth token response must be an object")

        access_token = str(body.get("access_token") or "").strip()
        if not access_token:
            self.auth_health = AuthHealth.REVOKED
            raise AuthorizationError("Google OAuth refresh response omitted access_token")

        expires_in_raw = body.get("expires_in", 3600)
        expires_in = int(expires_in_raw) if isinstance(expires_in_raw, (int, float)) else 3600
        self._access_token = access_token
        self._expires_at = now + timedelta(seconds=max(60, expires_in))

        rotated_refresh = str(body.get("refresh_token") or "").strip()
        if rotated_refresh and rotated_refresh != self._grant.refresh_token:
            if self._update_write_path is None:
                raise AuthorizationError("Google rotated refresh_token but no protected write-back path is configured")
            updated_grant = OAuthGrant(
                client_id=self._grant.client_id,
                client_secret=self._grant.client_secret,
                refresh_token=rotated_refresh,
                account_email=self._grant.account_email,
                account_subject=self._grant.account_subject,
                scopes=self._grant.scopes,
                token_uri=self._grant.token_uri,
            )
            persist_oauth_grant_file(
                updated_grant,
                target_path=self._update_write_path,
                company_key=self._company_key,
                encrypted=self._encrypt_on_write,
                envelope_key=self._envelope_key,
            )
            self._grant = updated_grant
            self.auth_health = AuthHealth.REFRESHED
        else:
            self.auth_health = AuthHealth.HEALTHY
        return access_token
