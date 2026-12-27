"""Separate administrative CLI for Google calendar provisioning, ACLs, and offline OAuth enrollment."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from calendar_publisher.crypto import read_key_file
from calendar_publisher.google_admin import GoogleCalendarAdminClient
from calendar_publisher.google_auth import (
    GOOGLE_RUNTIME_ACL_READ_SCOPE,
    GOOGLE_RUNTIME_ADOPTED_SCOPE,
    GOOGLE_RUNTIME_CALENDAR_READ_SCOPE,
    GOOGLE_RUNTIME_OWNED_SCOPE,
    OfflineTokenManager,
    build_authorization_url,
    exchange_authorization_code,
    generate_pkce_challenge,
    load_oauth_grant_file,
    persist_oauth_grant_file,
    revoke_oauth_token,
)
from calendar_publisher.models import ExitCode, PublisherError


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="erpnext-calendar-provision",
        description="Administrative calendar provisioning and offline OAuth helper (separate from runtime publisher).",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    auth_url = sub.add_parser("authorize-url", help="Generate offline PKCE S256 authorization URL.")
    auth_url.add_argument("--client-id", required=True)
    auth_url.add_argument("--redirect-uri", required=True)
    auth_url.add_argument("--mode", choices=["owned", "adopted"], default="owned")
    auth_url.add_argument("--login-hint")

    exchange = sub.add_parser("exchange-code", help="Exchange PKCE code and store offline grant.")
    exchange.add_argument("--token-url", default="https://oauth2.googleapis.com/token")
    exchange.add_argument("--userinfo-url", default="https://openidconnect.googleapis.com/v1/userinfo")
    exchange.add_argument("--client-id", required=True)
    exchange.add_argument("--client-secret", required=True)
    exchange.add_argument("--code", required=True)
    exchange.add_argument("--redirect-uri", required=True)
    exchange.add_argument("--code-verifier", required=True)
    exchange.add_argument("--expected-account", required=True)
    exchange.add_argument("--company-key", required=True)
    exchange.add_argument("--output-file", required=True)
    exchange.add_argument("--envelope-key-file")

    revoke = sub.add_parser("revoke", help="Revoke a Google OAuth refresh token from a grant file.")
    revoke.add_argument("--grant-file", required=True)
    revoke.add_argument("--company-key", required=True)
    revoke.add_argument("--expected-account", required=True)
    revoke.add_argument("--revoke-url", default="https://oauth2.googleapis.com/revoke")
    revoke.add_argument("--envelope-key-file")

    discover = sub.add_parser("discover", help="Discover calendars accessible to the administrative identity.")
    discover.add_argument("--admin-grant-file", required=True)
    discover.add_argument("--company-key", required=True)
    discover.add_argument("--expected-admin-account", required=True)
    discover.add_argument("--api-base-url", default="https://www.googleapis.com/calendar/v3")
    discover.add_argument("--token-url", default="https://oauth2.googleapis.com/token")
    discover.add_argument("--envelope-key-file")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.action == "authorize-url":
            pkce = generate_pkce_challenge()
            event_scope = GOOGLE_RUNTIME_OWNED_SCOPE if args.mode == "owned" else GOOGLE_RUNTIME_ADOPTED_SCOPE
            scopes = (event_scope, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE)
            url = build_authorization_url(
                client_id=args.client_id,
                redirect_uri=args.redirect_uri,
                scopes=scopes,
                pkce=pkce,
                login_hint=args.login_hint,
            )
            print(
                json.dumps(
                    {
                        "authorization_url": url,
                        "code_verifier": pkce.code_verifier,
                        "state": pkce.state,
                    },
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)

        if args.action == "exchange-code":
            grant = exchange_authorization_code(
                token_url=args.token_url,
                userinfo_url=args.userinfo_url,
                client_id=args.client_id,
                client_secret=args.client_secret,
                code=args.code,
                redirect_uri=args.redirect_uri,
                code_verifier=args.code_verifier,
                expected_account=args.expected_account,
                expected_scopes=(GOOGLE_RUNTIME_OWNED_SCOPE,),
            )
            key = read_key_file(Path(args.envelope_key_file)) if args.envelope_key_file else None
            persist_oauth_grant_file(
                grant,
                target_path=Path(args.output_file),
                company_key=args.company_key,
                encrypted=key is not None,
                envelope_key=key,
            )
            print(json.dumps({"status": "stored", "account_email": grant.account_email}, sort_keys=True))
            return int(ExitCode.OK)

        if args.action == "revoke":
            key = read_key_file(Path(args.envelope_key_file)) if args.envelope_key_file else None
            grant, _ = load_oauth_grant_file(
                Path(args.grant_file),
                company_key=args.company_key,
                expected_account=args.expected_account,
                default_token_uri="https://oauth2.googleapis.com/token",
                envelope_key=key,
            )
            revoke_oauth_token(revoke_url=args.revoke_url, token=grant.refresh_token)
            print(json.dumps({"status": "revoked", "account_email": grant.account_email}, sort_keys=True))
            return int(ExitCode.OK)

        if args.action == "discover":
            key = read_key_file(Path(args.envelope_key_file)) if args.envelope_key_file else None
            grant, _ = load_oauth_grant_file(
                Path(args.admin_grant_file),
                company_key=args.company_key,
                expected_account=args.expected_admin_account,
                default_token_uri=args.token_url,
                envelope_key=key,
            )
            tokens = OfflineTokenManager(grant, company_key=args.company_key, update_write_path=None)
            admin = GoogleCalendarAdminClient(api_base_url=args.api_base_url, token_manager=tokens)
            try:
                calendars = admin.discover_calendars()
            finally:
                admin.close()
                tokens.close()
            print(
                json.dumps(
                    [
                        {
                            "calendar_id": c.calendar_id,
                            "summary": c.summary,
                            "timezone": c.timezone,
                            "data_owner": c.data_owner,
                            "access_role": c.access_role,
                        }
                        for c in calendars
                    ],
                    sort_keys=True,
                )
            )
            return int(ExitCode.OK)
    except PublisherError as exc:
        print(
            json.dumps({"status": "failed", "failure_class": exc.failure_class.value}, sort_keys=True), file=sys.stderr
        )
        return int(exc.exit_code)
    return int(ExitCode.RUNTIME_ERROR)
