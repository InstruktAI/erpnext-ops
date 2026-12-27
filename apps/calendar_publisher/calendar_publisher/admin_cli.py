"""Separate administrative CLI for Google calendar provisioning, managed ACLs, subscription, and offline OAuth."""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from calendar_publisher.crypto import atomic_write_private_file, read_key_file
from calendar_publisher.google_admin import (
    AclGrantRecord,
    GoogleCalendarAdminClient,
    subscribe_member_calendar,
)
from calendar_publisher.google_auth import (
    GOOGLE_AUTH_URL,
    GOOGLE_EMAIL_SCOPE,
    GOOGLE_OPENID_SCOPE,
    GOOGLE_RUNTIME_ACL_READ_SCOPE,
    GOOGLE_RUNTIME_ADOPTED_SCOPE,
    GOOGLE_RUNTIME_CALENDAR_READ_SCOPE,
    GOOGLE_RUNTIME_OWNED_SCOPE,
    GOOGLE_TOKEN_URL,
    OfflineTokenManager,
    build_authorization_request,
    exchange_authorization_code,
    load_oauth_grant_file,
    persist_oauth_grant_file,
    revoke_oauth_token,
)
from calendar_publisher.models import (
    PACKAGE_NAME,
    SYNTHETIC_LOOPBACK_ENV,
    ConfigValidationError,
    ExitCode,
    GoogleEndpointRole,
    PublisherError,
    validate_google_origin,
)


def _is_synthetic_identity(value: str | None) -> bool:
    """Return True only when a principal or domain explicitly uses the RFC 2606 `.invalid` synthetic domain."""
    if not value:
        return False
    cleaned = value.strip().lower()
    if "@" in cleaned:
        _, _, domain = cleaned.rpartition("@")
        return domain.endswith(".invalid")
    return cleaned.endswith(".invalid")


def _resolve_synthetic_loopback(
    env_flag: bool,
    *,
    identities: Sequence[str | None],
) -> bool:
    """Permit loopback endpoints only when BOTH the synthetic opt-in env flag AND an RFC 2606 `.invalid` identity hold."""
    return env_flag and any(_is_synthetic_identity(item) for item in identities)


def _read_secret_file(path: Path, *, label: str) -> str:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigValidationError(f"unable to read {label} file") from exc
    if not value:
        raise ConfigValidationError(f"{label} file is empty")
    return value


def _load_admin_client(
    args: argparse.Namespace,
    *,
    allow_synthetic_loopback: bool,
) -> tuple[OfflineTokenManager, GoogleCalendarAdminClient]:
    validate_google_origin(
        args.token_url,
        role=GoogleEndpointRole.OAUTH_TOKEN,
        label="token_url",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    validate_google_origin(
        args.api_base_url,
        role=GoogleEndpointRole.CALENDAR_API,
        label="api_base_url",
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    key = read_key_file(Path(args.envelope_key_file)) if args.envelope_key_file else None
    grant, _ = load_oauth_grant_file(
        Path(args.admin_grant_file),
        company_key=args.company_key,
        expected_account=args.expected_admin_account,
        expected_token_uri=args.token_url,
        envelope_key=key,
        require_encrypted=not bool(args.plaintext_grant),
        require_runtime_scopes=False,
        allow_synthetic_loopback=allow_synthetic_loopback,
        app_id=args.app_id,
    )
    tokens = OfflineTokenManager(grant, company_key=args.company_key, update_write_path=None)
    admin = GoogleCalendarAdminClient(
        api_base_url=args.api_base_url,
        token_manager=tokens,
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    return tokens, admin


def _load_acl_inventory(path: Path, *, must_exist: bool = False) -> dict[str, list[AclGrantRecord]]:
    if not path.exists():
        if must_exist:
            raise ConfigValidationError(f"managed ACL inventory file does not exist: {path}")
        return {}
    try:
        raw_obj: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigValidationError("unable to parse managed ACL inventory file") from exc
    if not isinstance(raw_obj, Mapping):
        raise ConfigValidationError("managed ACL inventory root must be a JSON object")
    inventory: dict[str, list[AclGrantRecord]] = {}
    for cal_id, raw_grants in raw_obj.items():
        if not isinstance(cal_id, str) or not isinstance(raw_grants, list):
            raise ConfigValidationError("managed ACL inventory entries must map calendar_id to list of grants")
        records: list[AclGrantRecord] = []
        for entry in raw_grants:
            if not isinstance(entry, Mapping):
                raise ConfigValidationError("managed ACL inventory grant must be an object")
            records.append(
                AclGrantRecord(
                    rule_id=str(entry.get("rule_id") or ""),
                    role=str(entry.get("role") or ""),
                    scope_type=str(entry.get("scope_type") or ""),
                    scope_value=str(entry.get("scope_value") or "").lower(),
                )
            )
        inventory[cal_id] = records
    return inventory


def _save_acl_inventory(path: Path, inventory: Mapping[str, Sequence[AclGrantRecord]]) -> None:
    serialized = {cal_id: [rec.to_dict() for rec in records] for cal_id, records in sorted(inventory.items())}
    atomic_write_private_file(path, (json.dumps(serialized, sort_keys=True, indent=2) + "\n").encode("utf-8"))


def _add_admin_auth_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--admin-grant-file", required=True)
    parser.add_argument("--company-key", required=True)
    parser.add_argument("--expected-admin-account", required=True)
    parser.add_argument("--api-base-url", default="https://www.googleapis.com/calendar/v3")
    parser.add_argument("--token-url", default=GOOGLE_TOKEN_URL)
    parser.add_argument("--envelope-key-file")
    parser.add_argument(
        "--plaintext-grant",
        action="store_true",
        help="Explicitly allow reading a tmpfs/ephemeral plaintext admin grant file.",
    )
    parser.add_argument("--app-id", default=PACKAGE_NAME)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="erpnext-calendar-provision",
        description="Administrative calendar provisioning and offline OAuth helper (separate from runtime publisher).",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    auth_url = sub.add_parser("authorize-url", help="Generate offline PKCE S256 authorization URL and save PKCE state.")
    auth_url.add_argument("--client-id", required=True)
    auth_url.add_argument("--redirect-uri", required=True)
    auth_url.add_argument("--mode", choices=["owned", "adopted"], default="adopted")
    auth_url.add_argument("--state-output-file", required=True, help="Private 0600 file to store PKCE verifier/state.")
    auth_url.add_argument("--auth-url", default=GOOGLE_AUTH_URL)
    auth_url.add_argument("--token-url", default=GOOGLE_TOKEN_URL)
    auth_url.add_argument("--login-hint")

    exchange = sub.add_parser("exchange-code", help="Exchange PKCE code using private secret/state files.")
    exchange.add_argument("--token-url", default=GOOGLE_TOKEN_URL)
    exchange.add_argument("--userinfo-url", default="https://openidconnect.googleapis.com/v1/userinfo")
    exchange.add_argument("--client-id", required=True)
    exchange.add_argument("--client-secret-file", required=True)
    exchange.add_argument("--code-file", required=True)
    exchange.add_argument("--pkce-state-file", required=True)
    exchange.add_argument("--received-state", required=True)
    exchange.add_argument("--expected-account", required=True)
    exchange.add_argument("--company-key", required=True)
    exchange.add_argument("--output-file", required=True)
    exchange.add_argument("--envelope-key-file")
    exchange.add_argument(
        "--plaintext-for-host-import",
        action="store_true",
        help="Write plaintext payload solely for immediate import via hosting/guest-app.sh credential set.",
    )
    exchange.add_argument("--app-id", default=PACKAGE_NAME)

    revoke = sub.add_parser("revoke", help="Revoke a Google OAuth refresh token from a grant file.")
    revoke.add_argument("--grant-file", required=True)
    revoke.add_argument("--company-key", required=True)
    revoke.add_argument("--expected-account", required=True)
    revoke.add_argument("--revoke-url", default="https://oauth2.googleapis.com/revoke")
    revoke.add_argument("--token-url", default=GOOGLE_TOKEN_URL)
    revoke.add_argument("--envelope-key-file")
    revoke.add_argument("--plaintext-grant", action="store_true")
    revoke.add_argument("--app-id", default=PACKAGE_NAME)

    discover = sub.add_parser("discover", help="Discover calendars accessible to the administrative identity.")
    _add_admin_auth_args(discover)

    adopt = sub.add_parser("adopt", help="Adopt an existing secondary calendar strictly by immutable ID.")
    _add_admin_auth_args(adopt)
    adopt.add_argument("--calendar-id", required=True)
    adopt.add_argument("--expected-data-owner", required=True)
    adopt.add_argument("--expected-timezone", default="")

    create = sub.add_parser("create", help="Create a new company-owned secondary calendar.")
    _add_admin_auth_args(create)
    create.add_argument("--summary", required=True)
    create.add_argument("--timezone", required=True)

    sync_acl = sub.add_parser("sync-acl", help="Grant audience reader groups and publisher writer ACLs.")
    _add_admin_auth_args(sync_acl)
    sync_acl.add_argument("--calendar-id", required=True)
    sync_acl.add_argument("--reader-group", action="append", required=True)
    sync_acl.add_argument("--writer-account", action="append", required=True)
    sync_acl.add_argument(
        "--inventory-file",
        required=True,
        help="Private file recording newly created managed ACL grants incrementally for safe retirement.",
    )

    revoke_acl = sub.add_parser("revoke-acl", help="Revoke only unchanged publisher-managed ACL grants.")
    _add_admin_auth_args(revoke_acl)
    revoke_acl.add_argument("--calendar-id", required=True)
    revoke_acl.add_argument("--inventory-file", required=True)

    subscribe = sub.add_parser("subscribe", help="Subscribe a company member's CalendarList to a shared calendar.")
    subscribe.add_argument("--calendar-id", required=True)
    subscribe.add_argument("--member-token-file", required=True)
    subscribe.add_argument("--member-email", default="")
    subscribe.add_argument("--api-base-url", default="https://www.googleapis.com/calendar/v3")

    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    environ = env if env is not None else os.environ
    env_loopback = environ.get(SYNTHETIC_LOOPBACK_ENV) == "1"
    calls_tracker: dict[str, int] = {"admin": 0, "oauth": 0}

    try:
        if args.action == "authorize-url":
            allow_loopback = _resolve_synthetic_loopback(env_loopback, identities=(args.login_hint,))
            event_scope = GOOGLE_RUNTIME_OWNED_SCOPE if args.mode == "owned" else GOOGLE_RUNTIME_ADOPTED_SCOPE
            scopes = (
                GOOGLE_OPENID_SCOPE,
                GOOGLE_EMAIL_SCOPE,
                event_scope,
                GOOGLE_RUNTIME_CALENDAR_READ_SCOPE,
                GOOGLE_RUNTIME_ACL_READ_SCOPE,
            )
            url, pkce = build_authorization_request(
                client_id=args.client_id,
                redirect_uri=args.redirect_uri,
                scopes=scopes,
                login_hint=args.login_hint,
                auth_endpoint=args.auth_url,
                token_endpoint=args.token_url,
                allow_synthetic_loopback=allow_loopback,
            )
            state_path = Path(args.state_output_file)
            state_payload = {
                "client_id": args.client_id,
                "code_verifier": pkce.code_verifier,
                "mode": args.mode,
                "redirect_uri": args.redirect_uri,
                "scopes": list(scopes),
                "state": pkce.state,
            }
            atomic_write_private_file(
                state_path,
                (json.dumps(state_payload, sort_keys=True, indent=2) + "\n").encode("utf-8"),
            )
            print(
                json.dumps(
                    {
                        "api_calls": dict(calls_tracker),
                        "authorization_url": url,
                        "mode": args.mode,
                        "state_file": str(state_path),
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)

        if args.action == "exchange-code":
            allow_loopback = _resolve_synthetic_loopback(env_loopback, identities=(args.expected_account,))
            if not args.envelope_key_file and not args.plaintext_for_host_import:
                raise ConfigValidationError(
                    "exchange-code requires --envelope-key-file unless --plaintext-for-host-import is explicitly set"
                )
            client_secret = _read_secret_file(Path(args.client_secret_file), label="client-secret")
            code = _read_secret_file(Path(args.code_file), label="authorization-code")
            try:
                raw_state: object = json.loads(Path(args.pkce_state_file).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ConfigValidationError("unable to read pkce-state-file") from exc
            if not isinstance(raw_state, Mapping):
                raise ConfigValidationError("pkce-state-file must be a JSON object")
            code_verifier = str(raw_state.get("code_verifier") or "").strip()
            expected_state = str(raw_state.get("state") or "").strip()
            redirect_uri = str(raw_state.get("redirect_uri") or "").strip()
            raw_scopes = raw_state.get("scopes")
            exchange_scopes: tuple[str, ...] = (
                tuple(str(s) for s in raw_scopes)
                if isinstance(raw_scopes, list) and all(isinstance(s, str) for s in raw_scopes)
                else (GOOGLE_OPENID_SCOPE, GOOGLE_EMAIL_SCOPE)
            )
            if not code_verifier or not expected_state or not redirect_uri:
                raise ConfigValidationError("pkce-state-file is missing code_verifier, state, or redirect_uri")

            def _inc_oauth() -> None:
                calls_tracker["oauth"] += 1

            grant, _ = exchange_authorization_code(
                token_url=args.token_url,
                userinfo_url=args.userinfo_url,
                client_id=args.client_id,
                client_secret=client_secret,
                code=code,
                redirect_uri=redirect_uri,
                code_verifier=code_verifier,
                expected_state=expected_state,
                received_state=args.received_state,
                expected_account=args.expected_account,
                scopes=exchange_scopes,
                allow_synthetic_loopback=allow_loopback,
                on_call=_inc_oauth,
            )
            key = read_key_file(Path(args.envelope_key_file)) if args.envelope_key_file else None
            persist_oauth_grant_file(
                grant,
                target_path=Path(args.output_file),
                company_key=args.company_key,
                encrypted=key is not None,
                envelope_key=key,
                app_id=args.app_id,
            )
            print(
                json.dumps(
                    {
                        "account_email": grant.account_email,
                        "api_calls": dict(calls_tracker),
                        "encrypted": key is not None,
                        "status": "stored",
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)

        if args.action == "revoke":
            allow_loopback = _resolve_synthetic_loopback(env_loopback, identities=(args.expected_account,))
            key = read_key_file(Path(args.envelope_key_file)) if args.envelope_key_file else None
            grant, _ = load_oauth_grant_file(
                Path(args.grant_file),
                company_key=args.company_key,
                expected_account=args.expected_account,
                expected_token_uri=args.token_url,
                envelope_key=key,
                require_encrypted=not bool(args.plaintext_grant),
                require_runtime_scopes=False,
                allow_synthetic_loopback=allow_loopback,
                app_id=args.app_id,
            )

            def _inc_revoke_oauth() -> None:
                calls_tracker["oauth"] += 1

            revoke_oauth_token(
                revoke_url=args.revoke_url,
                token=grant.refresh_token,
                allow_synthetic_loopback=allow_loopback,
                on_call=_inc_revoke_oauth,
            )
            print(
                json.dumps(
                    {
                        "account_email": grant.account_email,
                        "api_calls": dict(calls_tracker),
                        "status": "revoked",
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)

        if args.action == "discover":
            allow_loopback = _resolve_synthetic_loopback(env_loopback, identities=(args.expected_admin_account,))
            tokens, admin = _load_admin_client(args, allow_synthetic_loopback=allow_loopback)
            try:
                calendars = admin.discover_calendars()
            finally:
                calls_tracker["admin"] = admin.api_calls
                calls_tracker["oauth"] = tokens.api_calls
                admin.close()
                tokens.close()
            print(
                json.dumps(
                    {
                        "api_calls": dict(calls_tracker),
                        "calendars": [
                            {
                                "access_role": c.access_role,
                                "calendar_id": c.calendar_id,
                                "data_owner": c.data_owner,
                                "summary": c.summary,
                                "timezone": c.timezone,
                            }
                            for c in calendars
                        ],
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)

        if args.action == "adopt":
            allow_loopback = _resolve_synthetic_loopback(env_loopback, identities=(args.expected_admin_account,))
            tokens, admin = _load_admin_client(args, allow_synthetic_loopback=allow_loopback)
            try:
                cal = admin.adopt_calendar(
                    args.calendar_id,
                    expected_data_owner=args.expected_data_owner,
                    expected_timezone=args.expected_timezone,
                )
            finally:
                calls_tracker["admin"] = admin.api_calls
                calls_tracker["oauth"] = tokens.api_calls
                admin.close()
                tokens.close()
            print(
                json.dumps(
                    {
                        "api_calls": dict(calls_tracker),
                        "calendar_id": cal.calendar_id,
                        "data_owner": cal.data_owner,
                        "ownership_mode": "adopted",
                        "summary": cal.summary,
                        "timezone": cal.timezone,
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)

        if args.action == "create":
            allow_loopback = _resolve_synthetic_loopback(env_loopback, identities=(args.expected_admin_account,))
            tokens, admin = _load_admin_client(args, allow_synthetic_loopback=allow_loopback)
            try:
                cal = admin.create_calendar(summary=args.summary, timezone=args.timezone)
            finally:
                calls_tracker["admin"] = admin.api_calls
                calls_tracker["oauth"] = tokens.api_calls
                admin.close()
                tokens.close()
            print(
                json.dumps(
                    {
                        "api_calls": dict(calls_tracker),
                        "calendar_id": cal.calendar_id,
                        "data_owner": cal.data_owner,
                        "ownership_mode": "owned",
                        "summary": cal.summary,
                        "timezone": cal.timezone,
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)

        if args.action == "sync-acl":
            allow_loopback = _resolve_synthetic_loopback(env_loopback, identities=(args.expected_admin_account,))
            inv_path = Path(args.inventory_file)
            inventory = _load_acl_inventory(inv_path, must_exist=False)

            def _record_incrementally(rec: AclGrantRecord) -> None:
                existing = {r.rule_id: r for r in inventory.get(args.calendar_id, [])}
                existing[rec.rule_id] = rec
                inventory[args.calendar_id] = list(existing.values())
                _save_acl_inventory(inv_path, inventory)

            tokens, admin = _load_admin_client(args, allow_synthetic_loopback=allow_loopback)
            try:
                managed = admin.sync_audience_acls(
                    args.calendar_id,
                    reader_groups=args.reader_group,
                    writer_accounts=args.writer_account,
                    on_grant_created=_record_incrementally,
                )
            finally:
                calls_tracker["admin"] = admin.api_calls
                calls_tracker["oauth"] = tokens.api_calls
                admin.close()
                tokens.close()
            if args.calendar_id not in inventory:
                inventory[args.calendar_id] = []
                _save_acl_inventory(inv_path, inventory)
            print(
                json.dumps(
                    {
                        "api_calls": dict(calls_tracker),
                        "calendar_id": args.calendar_id,
                        "managed_grants": [rec.to_dict() for rec in managed],
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)

        if args.action == "revoke-acl":
            allow_loopback = _resolve_synthetic_loopback(env_loopback, identities=(args.expected_admin_account,))
            inv_path = Path(args.inventory_file)
            inventory = _load_acl_inventory(inv_path, must_exist=True)
            if args.calendar_id not in inventory:
                raise ConfigValidationError(
                    f"managed ACL inventory has no record for calendar '{args.calendar_id}'; refusing uncertain revocation"
                )
            recorded = inventory[args.calendar_id]
            tokens, admin = _load_admin_client(args, allow_synthetic_loopback=allow_loopback)
            try:
                revoked, skipped = admin.revoke_managed_acls(args.calendar_id, recorded)
            finally:
                calls_tracker["admin"] = admin.api_calls
                calls_tracker["oauth"] = tokens.api_calls
                admin.close()
                tokens.close()
            remaining = [rec for rec in recorded if rec.rule_id not in set(revoked)]
            if remaining:
                inventory[args.calendar_id] = remaining
            else:
                inventory.pop(args.calendar_id, None)
            _save_acl_inventory(inv_path, inventory)
            print(
                json.dumps(
                    {
                        "api_calls": dict(calls_tracker),
                        "calendar_id": args.calendar_id,
                        "revoked": list(revoked),
                        "skipped_changed": list(skipped),
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)

        if args.action == "subscribe":
            allow_loopback = _resolve_synthetic_loopback(env_loopback, identities=(args.member_email,))
            member_token = _read_secret_file(Path(args.member_token_file), label="member-token")

            def _inc_sub_admin() -> None:
                calls_tracker["admin"] += 1

            sub_result, _ = subscribe_member_calendar(
                api_base_url=args.api_base_url,
                member_token=member_token,
                calendar_id=args.calendar_id,
                allow_synthetic_loopback=allow_loopback,
                on_call=_inc_sub_admin,
            )
            print(
                json.dumps(
                    {
                        "api_calls": dict(calls_tracker),
                        "calendar_id": str(sub_result.get("id") or args.calendar_id),
                        "status": "subscribed",
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)
    except PublisherError as exc:
        print(
            json.dumps(
                {
                    "api_calls": dict(calls_tracker),
                    "failure_class": exc.failure_class.value,
                    "status": "failed",
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return int(exc.exit_code)
    return int(ExitCode.RUNTIME_ERROR)
