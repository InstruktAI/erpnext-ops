"""Scenario-bound functional acceptance tests for calendar_publisher (UC-CP1 through UC-CP17)."""

import fcntl
import io
import json
import os
import subprocess
import sys
import tarfile
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from calendar_publisher import admin_cli, cli
from calendar_publisher.crypto import (
    EnvelopeContext,
    atomic_write_private_file,
    decrypt_grant_envelope,
    encrypt_grant_envelope,
    generate_key,
)
from calendar_publisher.google_auth import (
    GOOGLE_ADMIN_CALENDAR_SCOPE,
    GOOGLE_EMAIL_SCOPE,
    GOOGLE_OPENID_SCOPE,
    GOOGLE_RUNTIME_ACL_READ_SCOPE,
    GOOGLE_RUNTIME_ADOPTED_SCOPE,
    GOOGLE_RUNTIME_CALENDAR_READ_SCOPE,
    GOOGLE_RUNTIME_OWNED_SCOPE,
)
from calendar_publisher.locking import resolve_effective_lock_path
from calendar_publisher.models import (
    CREDENTIAL_SLOT_ERP_API_TOKEN,
    CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT,
    CREDENTIAL_SLOT_OWNERSHIP_KEY,
    PACKAGE_NAME,
    PACKAGE_VERSION,
    SYNTHETIC_LOOPBACK_ENV,
    AwayLabel,
    CalendarOwnershipMode,
    CommandName,
    ConfigValidationError,
    ExitCode,
    FailureClass,
    PartialDayLabel,
    ResultStatus,
    SegmentRole,
)
from calendar_publisher.packaging import (
    build_package_wheel,
    build_release_bundle,
    build_wheelhouse_release,
    sha256_file,
    verify_release_bundle,
)
from calendar_publisher.projection import derive_logical_key, derive_provider_event_id
from calendar_publisher.state_and_alerts import STATE_FILENAME
from syrupy.assertion import SnapshotAssertion

from tests.calendar_publisher.emulators import (
    FrappeEmulatorState,
    GoogleCalendarRecord,
    GoogleEmulatorState,
    run_frappe_emulator,
    run_google_emulator,
)

SPEC_ID = "project/erpnext-ops/spec/feature/calendar-publisher/absence-publication"
ERP_ROLE = "Calendar Publisher Read"
REPO_ROOT = Path(__file__).resolve().parents[2]
SYNTHETIC_ADMIN_ENV = {SYNTHETIC_LOOPBACK_ENV: "1"}
DEFAULT_ADOPTED_SCOPES = (
    GOOGLE_OPENID_SCOPE,
    GOOGLE_EMAIL_SCOPE,
    GOOGLE_RUNTIME_ADOPTED_SCOPE,
    GOOGLE_RUNTIME_CALENDAR_READ_SCOPE,
    GOOGLE_RUNTIME_ACL_READ_SCOPE,
)
DEFAULT_OWNED_SCOPES = (
    GOOGLE_OPENID_SCOPE,
    GOOGLE_EMAIL_SCOPE,
    GOOGLE_RUNTIME_OWNED_SCOPE,
    GOOGLE_RUNTIME_CALENDAR_READ_SCOPE,
    GOOGLE_RUNTIME_ACL_READ_SCOPE,
)


def _write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(payload), sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _event_date(event: Mapping[str, object], key: str) -> str:
    raw = event.get(key)
    if isinstance(raw, Mapping):
        return str(raw.get("date") or "")
    return ""


def _setup_company_fixture(
    root: Path,
    *,
    company_key: str,
    site_fqdn: str,
    accounting_company: str,
    erp_url: str,
    google_url: str,
    calendar_id: str,
    audience: str,
    reader_group: str,
    publisher_email: str,
    data_owner: str,
    timezone: str,
    erp_user: str,
    erp_token: str,
    refresh_token: str,
    client_id: str,
    client_secret: str,
    enabled: bool = True,
    ownership_mode: CalendarOwnershipMode = CalendarOwnershipMode.OWNED,
    expected_display_name_field: str = "first_name",
    grant_scopes: tuple[str, ...] = DEFAULT_ADOPTED_SCOPES,
    encrypt_grant: bool = True,
    host_lock_held: bool = False,
    explicit_lock_file: bool = False,
    away_label: AwayLabel = AwayLabel.AWAY,
    partial_day_label: PartialDayLabel = PartialDayLabel.HALF_DAY,
    mappings_override: list[dict[str, object]] | None = None,
    page_size: int = 100,
) -> tuple[dict[str, str], Path, Path, Path, Path, Path, bytes]:
    config_file = root / "config.json"
    creds_dir = root / "creds"
    updates_dir = root / "cred-updates"
    state_dir = root / "state"
    result_file = root / "result.json"
    lock_file = root / "publisher.lock"
    key_file = root / "envelope.key"
    creds_dir.mkdir(parents=True, exist_ok=True)
    updates_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)

    ownership_key = generate_key()
    envelope_key = generate_key()
    atomic_write_private_file(creds_dir / CREDENTIAL_SLOT_OWNERSHIP_KEY, ownership_key.hex().encode("ascii"))
    atomic_write_private_file(creds_dir / CREDENTIAL_SLOT_ERP_API_TOKEN, erp_token.encode("utf-8"))
    atomic_write_private_file(key_file, envelope_key.hex().encode("ascii"))

    grant_payload: dict[str, object] = {
        "account_email": publisher_email,
        "account_subject": f"sub-{publisher_email}",
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "scopes": list(grant_scopes),
        "token_uri": f"{google_url}/oauth2/token",
    }
    if encrypt_grant:
        ctx = EnvelopeContext(
            company_key=company_key,
            app_id=PACKAGE_NAME,
            account_id=publisher_email,
            client_id=client_id,
        )
        grant_payload = encrypt_grant_envelope(grant_payload, key=envelope_key, context=ctx)
    _write_json(creds_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT, grant_payload)

    mappings: list[dict[str, object]] = (
        mappings_override
        if mappings_override is not None
        else [
            {
                "mapping_id": "people_absences",
                "kind": "approved_absence",
                "enabled": enabled,
                "away_label": away_label.value,
                "partial_day_label": partial_day_label.value,
                "destination": {
                    "calendar_id": calendar_id,
                    "audience": audience,
                    "ownership_mode": ownership_mode.value,
                    "expected_data_owner": data_owner,
                    "expected_reader_groups": [reader_group],
                    "expected_writer_accounts": [publisher_email],
                    "allowed_owner_accounts": [data_owner],
                },
            }
        ]
    )

    _write_json(
        config_file,
        {
            "schema_version": 1,
            "company_key": company_key,
            "site_fqdn": site_fqdn,
            "erpnext_base_url": erp_url,
            "accounting_company": accounting_company,
            "expected_source_user": erp_user,
            "expected_display_name_field": expected_display_name_field,
            "timezone": timezone,
            "google_api_base_url": f"{google_url}/calendar/v3",
            "google_oauth_token_url": f"{google_url}/oauth2/token",
            "google_oauth_revoke_url": f"{google_url}/oauth2/revoke",
            "expected_google_account": publisher_email,
            "page_size": page_size,
            "max_retries": 1,
            "mappings": mappings,
        },
    )

    env = {
        "INSTRUKT_APP_CONFIG_FILE": str(config_file),
        "INSTRUKT_APP_CREDENTIALS_DIR": str(creds_dir),
        "INSTRUKT_APP_CREDENTIAL_UPDATES_DIR": str(updates_dir),
        "INSTRUKT_APP_STATE_DIR": str(state_dir),
        "INSTRUKT_APP_RESULT_FILE": str(result_file),
        "INSTRUKT_APP_PACKAGE": PACKAGE_NAME,
        SYNTHETIC_LOOPBACK_ENV: "1",
    }
    if host_lock_held:
        env["INSTRUKT_APP_LOCK_HELD"] = "1"
    if explicit_lock_file:
        env["ERPNEXT_CALENDAR_PUBLISHER_LOCK_FILE"] = str(lock_file)
    if encrypt_grant:
        env["ERPNEXT_CALENDAR_PUBLISHER_KEY_FILE"] = str(key_file)
    return env, config_file, state_dir, result_file, updates_dir, key_file, ownership_key


def _seed_calendar(
    gstate: GoogleEmulatorState,
    *,
    calendar_id: str,
    summary: str,
    timezone: str,
    data_owner: str,
    publisher_email: str,
    reader_group: str,
) -> GoogleCalendarRecord:
    rec = GoogleCalendarRecord(
        calendar_id=calendar_id,
        summary=summary,
        timezone=timezone,
        data_owner=data_owner.lower(),
        acls={
            f"user:{data_owner.lower()}": {
                "id": f"user:{data_owner.lower()}",
                "role": "owner",
                "scope": {"type": "user", "value": data_owner.lower()},
            },
            f"user:{publisher_email.lower()}": {
                "id": f"user:{publisher_email.lower()}",
                "role": "writer",
                "scope": {"type": "user", "value": publisher_email.lower()},
            },
            f"group:{reader_group.lower()}": {
                "id": f"group:{reader_group.lower()}",
                "role": "reader",
                "scope": {"type": "group", "value": reader_group.lower()},
            },
        },
    )
    gstate.calendars[calendar_id] = rec
    gstate.calendar_lists.setdefault(data_owner.lower(), set()).add(calendar_id)
    return rec


def _active_events(cal: GoogleCalendarRecord) -> list[dict[str, object]]:
    return [ev for ev in cal.events.values() if ev.get("status") != "cancelled"]


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP1")
def test_pre_activation_validation_enforces_bindings_negative_access_ownership_and_acls(tmp_path: Path) -> None:
    """Validation passes only when bindings, read-only source denial, ownership, scopes, ACLs, custody, origins, and closed labels hold."""
    fstate = FrappeEmulatorState(
        site_fqdn="northwind.erpnext.invalid",
        users={"key1:sec1": ("cal-sync@northwind.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@northwind.invalid": {
                "company": "Northwind BV",
                "site_fqdn": "northwind.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Northwind BV", "first_name": "Nora", "bank_ac_no": "NL99BANK"}],
        leave_applications=[
            {
                "name": "LAP-001",
                "employee": "EMP-1",
                "company": "Northwind BV",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-06-10",
                "to_date": "2026-06-11",
                "half_day": 0,
                "half_day_date": None,
                "description": "Private medical reason",
                "leave_type": "Sick Leave",
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-nw",
        client_id="cid-nw",
        client_secret="csec-nw",
        account_email="cal-pub@northwind.invalid",
        account_subject="sub-pub",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal = _seed_calendar(
        gstate,
        calendar_id="people-nw@group.calendar.google.com",
        summary="People",
        timezone="Europe/Amsterdam",
        data_owner="ops-owner@northwind.invalid",
        publisher_email="cal-pub@northwind.invalid",
        reader_group="team@northwind.invalid",
    )

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, config_file, _, result_file, _, key_file, _ = _setup_company_fixture(
            tmp_path,
            company_key="northwind",
            site_fqdn="northwind.erpnext.invalid",
            accounting_company="Northwind BV",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@northwind.invalid",
            publisher_email="cal-pub@northwind.invalid",
            data_owner="ops-owner@northwind.invalid",
            timezone="Europe/Amsterdam",
            erp_user="cal-sync@northwind.invalid",
            erp_token="key1:sec1",
            refresh_token="rt-nw",
            client_id="cid-nw",
            client_secret="csec-nw",
            enabled=False,
        )

        # Without explicit synthetic loopback opt-in, loopback HTTP endpoints are rejected in production mode.
        prod_env = {k: v for k, v in env.items() if k != SYNTHETIC_LOOPBACK_ENV}
        assert cli.main([CommandName.CHECK.value], env=prod_env) == int(ExitCode.CONFIG_ERROR)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.CONFIG_ERROR.value

        # Disabled-by-default run performs zero provider writes and zero ERP writes.
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert _active_events(cal) == []

        # Valid pre-activation check passes with ZERO ERP write probes.
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.OK)
        assert json.loads(result_file.read_text(encoding="utf-8"))["status"] == ResultStatus.OK.value
        assert fstate.write_attempts == 0

        # Over-privileged ERP source fails closed on negative-access probe.
        fstate.allow_overprivileged_generic_leave = True
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert (
            json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.PERMISSION_ERROR.value
        )
        fstate.allow_overprivileged_generic_leave = False

        # Missing expected_display_name_field fails closed (never silently defaults).
        saved_cfg = json.loads(config_file.read_text(encoding="utf-8"))
        missing_field_cfg = dict(saved_cfg)
        missing_field_cfg.pop("expected_display_name_field")
        _write_json(config_file, missing_field_cfg)
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.CONFIG_ERROR.value

        # Mismatched expected_display_name_field fails closed.
        mismatch_cfg = dict(saved_cfg)
        mismatch_cfg["expected_display_name_field"] = "preferred_name"
        _write_json(config_file, mismatch_cfg)
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert (
            json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.PERMISSION_ERROR.value
        )
        _write_json(config_file, saved_cfg)

        # Insufficient scope (calendar.events.owned on admin-owned calendar) fails closed.
        creds_dir = Path(env["INSTRUKT_APP_CREDENTIALS_DIR"])
        grant_path = creds_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
        saved_encrypted_grant = grant_path.read_text(encoding="utf-8")
        envelope_key = bytes.fromhex(key_file.read_text(encoding="utf-8").strip())
        ctx = EnvelopeContext(
            company_key="northwind",
            app_id=PACKAGE_NAME,
            account_id="cal-pub@northwind.invalid",
            client_id="cid-nw",
        )
        _write_json(
            grant_path,
            encrypt_grant_envelope(
                {
                    "account_email": "cal-pub@northwind.invalid",
                    "account_subject": "sub-pub",
                    "client_id": "cid-nw",
                    "client_secret": "csec-nw",
                    "refresh_token": "rt-nw",
                    "scopes": list(DEFAULT_OWNED_SCOPES),
                    "token_uri": f"{google_url}/oauth2/token",
                },
                key=envelope_key,
                context=ctx,
            ),
        )
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert (
            json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.PERMISSION_ERROR.value
        )

        # Administrative scope on runtime grant fails closed.
        _write_json(
            grant_path,
            encrypt_grant_envelope(
                {
                    "account_email": "cal-pub@northwind.invalid",
                    "account_subject": "sub-pub",
                    "client_id": "cid-nw",
                    "client_secret": "csec-nw",
                    "refresh_token": "rt-nw",
                    "scopes": [GOOGLE_ADMIN_CALENDAR_SCOPE, GOOGLE_OPENID_SCOPE, GOOGLE_EMAIL_SCOPE],
                    "token_uri": f"{google_url}/oauth2/token",
                },
                key=envelope_key,
                context=ctx,
            ),
        )
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert (
            json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.PERMISSION_ERROR.value
        )

        # Plaintext runtime grant outside protected guest tmpfs custody fails closed.
        _write_json(
            grant_path,
            {
                "account_email": "cal-pub@northwind.invalid",
                "account_subject": "sub-pub",
                "client_id": "cid-nw",
                "client_secret": "csec-nw",
                "refresh_token": "rt-nw",
                "scopes": list(DEFAULT_ADOPTED_SCOPES),
                "token_uri": f"{google_url}/oauth2/token",
            },
        )
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.AUTH_ERROR)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.AUTH_ERROR.value
        grant_path.write_text(saved_encrypted_grant, encoding="utf-8")

        # Overbroad public ACL on destination calendar fails closed.
        cal.acls["default"] = {"id": "default", "role": "reader", "scope": {"type": "default", "value": ""}}
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert (
            json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.PERMISSION_ERROR.value
        )
        del cal.acls["default"]

        # Unapproved free-text templates or invalid label enums fail closed.
        for bad_mapping_patch in (
            {"full_day_template": "{display_name} ({reason})"},
            {"away_label": "sick leave"},
            {"partial_day_label": "away"},
        ):
            bad_cfg = json.loads(json.dumps(saved_cfg))
            bad_cfg["mappings"][0].update(bad_mapping_patch)
            _write_json(config_file, bad_cfg)
            assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
            assert (
                json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.CONFIG_ERROR.value
            )
        assert _active_events(cal) == []


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP2")
def test_preview_reports_destination_audience_sanitized_entries_and_diff_without_mutations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """Preview outputs destination, audience, sanitized entries, and all diff categories without mutating provider or leaking raw provider text."""
    fstate = FrappeEmulatorState(
        site_fqdn="acme.erpnext.invalid",
        users={"k:s": ("cal-sync@acme.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@acme.invalid": {
                "company": "Acme Solar",
                "site_fqdn": "acme.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[
            {"name": "EMP-1", "company": "Acme Solar", "first_name": "Elena"},
            {"name": "EMP-2", "company": "Acme Solar", "first_name": "Bram"},
        ],
        leave_applications=[
            {
                "name": "LAP-KEEP",
                "employee": "EMP-2",
                "company": "Acme Solar",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-07-08",
                "to_date": "2026-07-08",
                "half_day": 0,
                "half_day_date": None,
            },
            {
                "name": "LAP-UPD",
                "employee": "EMP-2",
                "company": "Acme Solar",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-07-10",
                "to_date": "2026-07-10",
                "half_day": 0,
                "half_day_date": None,
            },
            {
                "name": "LAP-DEL",
                "employee": "EMP-1",
                "company": "Acme Solar",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-07-12",
                "to_date": "2026-07-12",
                "half_day": 0,
                "half_day_date": None,
            },
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-acme",
        client_id="cid-acme",
        client_secret="csec-acme",
        account_email="pub@acme.invalid",
        account_subject="sub-acme",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal = _seed_calendar(
        gstate,
        calendar_id="people-acme@group.calendar.google.com",
        summary="Acme People",
        timezone="Europe/Lisbon",
        data_owner="admin@acme.invalid",
        publisher_email="pub@acme.invalid",
        reader_group="all-staff@acme.invalid",
    )
    cal.events["manual-1"] = {
        "id": "manual-1",
        "etag": '"manual-etag"',
        "status": "confirmed",
        "summary": "Company Townhall",
        "start": {"date": "2026-07-04"},
        "end": {"date": "2026-07-05"},
    }

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, config_file, state_dir, result_file, _, _, ownership_key = _setup_company_fixture(
            tmp_path,
            company_key="acme",
            site_fqdn="acme.erpnext.invalid",
            accounting_company="Acme Solar",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="all-staff@acme.invalid",
            publisher_email="pub@acme.invalid",
            data_owner="admin@acme.invalid",
            timezone="Europe/Lisbon",
            erp_user="cal-sync@acme.invalid",
            erp_token="k:s",
            refresh_token="rt-acme",
            client_id="cid-acme",
            client_secret="csec-acme",
            enabled=True,
        )
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        _ = capsys.readouterr()

        fstate.leave_applications[1]["to_date"] = "2026-07-11"
        fstate.leave_applications[2]["docstatus"] = 2
        fstate.leave_applications[2]["status"] = "Cancelled"
        fstate.leave_applications.append(
            {
                "name": "LAP-010",
                "employee": "EMP-1",
                "company": "Acme Solar",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-07-01",
                "to_date": "2026-07-03",
                "half_day": 1,
                "half_day_date": "2026-07-02",
                "description": "Dental appointment",
                "leave_type": "Sick Leave",
            }
        )
        del_lkey = derive_logical_key(
            ownership_key,
            company_key="acme",
            site_fqdn="acme.erpnext.invalid",
            accounting_company="Acme Solar",
            mapping_id="people_absences",
            calendar_id=cal.calendar_id,
            source_name="LAP-DEL",
            segment_role=SegmentRole.FULL,
        )
        del_event_id = derive_provider_event_id(ownership_key, logical_key=del_lkey, incarnation=0)
        cal.events[del_event_id]["summary"] = "UNCONTROLLED_PRIVATE_DRIFT_TEXT"

        disabled_cfg = json.loads(config_file.read_text(encoding="utf-8"))
        disabled_cfg["mappings"][0]["enabled"] = False
        _write_json(config_file, disabled_cfg)

        events_before = json.dumps(cal.events, sort_keys=True)
        exit_code = cli.main([CommandName.PREVIEW.value], env=env)
        captured = capsys.readouterr()

    assert exit_code == int(ExitCode.OK)
    normalized_preview = captured.out.replace(del_event_id, "<deleted-event-id>").rstrip("\n")
    assert normalized_preview == snapshot
    assert "api_calls source=" in captured.err
    assert "UNCONTROLLED_PRIVATE_DRIFT_TEXT" not in captured.out
    assert json.dumps(cal.events, sort_keys=True) == events_before
    assert not (state_dir / STATE_FILENAME).exists()
    result = json.loads(result_file.read_text(encoding="utf-8"))
    assert result["state_dirty"] is False
    assert result["metrics"] == {"created": 3, "updated": 1, "deleted": 1, "unchanged": 1, "errors": 0}


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP3")
def test_approved_absence_projection_handles_dates_half_days_and_excludes_private_data_and_fallback_events(
    tmp_path: Path,
) -> None:
    """Only submitted approved leaves project with exclusive dates and half-day splits; private data and fallback Events stay out."""
    fstate = FrappeEmulatorState(
        site_fqdn="sol.erpnext.invalid",
        users={"k:s": ("cal-sync@sol.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@sol.invalid": {
                "company": "Sol Co",
                "site_fqdn": "sol.erpnext.invalid",
                "display_name_field": "preferred_name",
            }
        },
        employees=[
            {"name": "EMP-1", "company": "Sol Co", "preferred_name": "Sam", "employee_name": "Samuel Private"},
            {"name": "EMP-2", "company": "Sol Co", "preferred_name": "Lia", "employee_name": "Lia Private"},
        ],
        leave_applications=[
            {
                "name": "LAP-LEAP",
                "employee": "EMP-1",
                "company": "Sol Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2028-02-29",
                "to_date": "2028-02-29",
                "half_day": 0,
                "half_day_date": None,
                "description": "Private medical detail",
                "leave_type": "Sick Leave",
            },
            {
                "name": "LAP-DST-HALF",
                "employee": "EMP-2",
                "company": "Sol Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-03-28",
                "to_date": "2026-03-30",
                "half_day": 1,
                "half_day_date": "2026-03-29",
                "description": "Family confidential reason",
                "leave_type": "Casual Leave",
            },
            {
                "name": "LAP-SINGLE-HALF",
                "employee": "EMP-1",
                "company": "Sol Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-05-04",
                "to_date": "2026-05-04",
                "half_day": 1,
                "half_day_date": "2026-05-04",
                "description": "Dentist",
                "leave_type": "Medical",
            },
            {
                "name": "LAP-OPEN",
                "employee": "EMP-1",
                "company": "Sol Co",
                "docstatus": 0,
                "status": "Open",
                "from_date": "2026-05-10",
                "to_date": "2026-05-11",
                "half_day": 0,
                "half_day_date": None,
            },
            {
                "name": "LAP-REJECTED",
                "employee": "EMP-2",
                "company": "Sol Co",
                "docstatus": 1,
                "status": "Rejected",
                "from_date": "2026-05-12",
                "to_date": "2026-05-13",
                "half_day": 0,
                "half_day_date": None,
            },
        ],
        events=[
            {
                "name": "EV-FALLBACK-1",
                "event_type": "Public",
                "event_category": "Other",
                "subject": "Sam away fallback",
                "starts_on": "2026-05-20 00:00:00",
                "ends_on": "2026-05-20 23:59:59",
                "all_day": 1,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-sol",
        client_id="cid-sol",
        client_secret="csec-sol",
        account_email="pub@sol.invalid",
        account_subject="sub-sol",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal = _seed_calendar(
        gstate,
        calendar_id="people-sol@group.calendar.google.com",
        summary="Sol People",
        timezone="Europe/Lisbon",
        data_owner="admin@sol.invalid",
        publisher_email="pub@sol.invalid",
        reader_group="staff@sol.invalid",
    )

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, _, _, _, _, _ = _setup_company_fixture(
            tmp_path,
            company_key="sol",
            site_fqdn="sol.erpnext.invalid",
            accounting_company="Sol Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="staff@sol.invalid",
            publisher_email="pub@sol.invalid",
            data_owner="admin@sol.invalid",
            timezone="Europe/Lisbon",
            erp_user="cal-sync@sol.invalid",
            erp_token="k:s",
            refresh_token="rt-sol",
            client_id="cid-sol",
            client_secret="csec-sol",
            expected_display_name_field="preferred_name",
            enabled=True,
        )
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)

    published = sorted(
        (
            (ev["start"], ev["end"], ev["summary"], ev["description"], ev["attendees"], ev["reminders"])
            for ev in _active_events(cal)
        ),
        key=lambda row: (str(row[0]), str(row[2])),
    )
    assert published == [
        (
            {"date": "2026-03-28"},
            {"date": "2026-03-29"},
            "Lia away",
            "",
            [],
            {"useDefault": False, "overrides": []},
        ),
        (
            {"date": "2026-03-29"},
            {"date": "2026-03-30"},
            "Lia away (half day)",
            "",
            [],
            {"useDefault": False, "overrides": []},
        ),
        (
            {"date": "2026-03-30"},
            {"date": "2026-03-31"},
            "Lia away",
            "",
            [],
            {"useDefault": False, "overrides": []},
        ),
        (
            {"date": "2026-05-04"},
            {"date": "2026-05-05"},
            "Sam away (half day)",
            "",
            [],
            {"useDefault": False, "overrides": []},
        ),
        (
            {"date": "2028-02-29"},
            {"date": "2028-03-01"},
            "Sam away",
            "",
            [],
            {"useDefault": False, "overrides": []},
        ),
    ]
    serialized_all = json.dumps(_active_events(cal))
    for secret_word in ("Sick Leave", "Casual Leave", "Private medical", "Samuel Private", "EV-FALLBACK", "LAP-"):
        assert secret_word not in serialized_all
    assert fstate.write_attempts == 0


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP4")
def test_paginated_reconciliation_handles_lifecycle_and_refuses_deletion_on_incomplete_scan(tmp_path: Path) -> None:
    """Complete paginated scans reconcile backfill, reschedule, amendment, cancel, and lost approval; incomplete scans delete nothing."""
    fstate = FrappeEmulatorState(
        site_fqdn="pag.erpnext.invalid",
        users={"k:s": ("cal-sync@pag.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@pag.invalid": {
                "company": "Paginated Co",
                "site_fqdn": "pag.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[
            {"name": "EMP-1", "company": "Paginated Co", "first_name": "Kai"},
            {"name": "EMP-2", "company": "Paginated Co", "first_name": "Mina"},
            {"name": "EMP-3", "company": "Paginated Co", "first_name": "Otto"},
        ],
        leave_applications=[
            {
                "name": "LAP-001",
                "employee": "EMP-1",
                "company": "Paginated Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-08-01",
                "to_date": "2026-08-02",
                "half_day": 0,
                "half_day_date": None,
            },
            {
                "name": "LAP-002",
                "employee": "EMP-2",
                "company": "Paginated Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-08-05",
                "to_date": "2026-08-06",
                "half_day": 0,
                "half_day_date": None,
            },
            {
                "name": "LAP-003",
                "employee": "EMP-3",
                "company": "Paginated Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-08-10",
                "to_date": "2026-08-10",
                "half_day": 0,
                "half_day_date": None,
            },
        ],
    )
    gstate = GoogleEmulatorState(event_page_size=1, acl_page_size=1, inject_empty_intermediate_page=True)
    gstate.register_grant(
        refresh_token="rt-pag",
        client_id="cid-pag",
        client_secret="csec-pag",
        account_email="pub@pag.invalid",
        account_subject="sub-pag",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal = _seed_calendar(
        gstate,
        calendar_id="people-pag@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@pag.invalid",
        publisher_email="pub@pag.invalid",
        reader_group="team@pag.invalid",
    )

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, _, result_file, _, _, _ = _setup_company_fixture(
            tmp_path,
            company_key="paginated",
            site_fqdn="pag.erpnext.invalid",
            accounting_company="Paginated Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@pag.invalid",
            publisher_email="pub@pag.invalid",
            data_owner="admin@pag.invalid",
            timezone="UTC",
            erp_user="cal-sync@pag.invalid",
            erp_token="k:s",
            refresh_token="rt-pag",
            client_id="cid-pag",
            client_secret="csec-pag",
            enabled=True,
            page_size=1,
        )
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert len(_active_events(cal)) == 3

        fstate.leave_applications[0]["to_date"] = "2026-08-03"
        fstate.leave_applications[1]["docstatus"] = 2
        fstate.leave_applications[1]["status"] = "Cancelled"
        fstate.leave_applications.append(
            {
                "name": "LAP-002-1",
                "employee": "EMP-2",
                "company": "Paginated Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-08-07",
                "to_date": "2026-08-08",
                "half_day": 0,
                "half_day_date": None,
            }
        )
        fstate.leave_applications[2]["status"] = "Rejected"

        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        remaining = {
            (str(ev["summary"]), _event_date(ev, "start"), _event_date(ev, "end")) for ev in _active_events(cal)
        }
        assert remaining == {
            ("Kai away", "2026-08-01", "2026-08-04"),
            ("Mina away", "2026-08-07", "2026-08-09"),
        }

        fstate.truncate_first_page = True
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.TRANSIENT.value
        assert len(_active_events(cal)) == 2
        fstate.truncate_first_page = False

        gstate.omit_next_sync_token = True
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
        assert len(_active_events(cal)) == 2
        gstate.omit_next_sync_token = False

        # Duplicate provider event ID across list pages MUST abort scan without deleting the surviving event.
        gstate.duplicate_event_id_on_list = True
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
        assert len(_active_events(cal)) == 2
        gstate.duplicate_event_id_on_list = False

        fstate.page_calls = 0
        fstate.mutate_on_second_page = {
            "name": "LAP-004",
            "employee": "EMP-3",
            "company": "Paginated Co",
            "docstatus": 1,
            "status": "Approved",
            "from_date": "2026-08-15",
            "to_date": "2026-08-15",
            "half_day": 0,
            "half_day_date": None,
        }
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
        assert len(_active_events(cal)) == 2


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP5")
def test_ambiguous_insert_retry_recovers_without_duplicates_and_preserves_unrelated_events(
    tmp_path: Path,
) -> None:
    """Ambiguous insert failure after provider commit recovers deterministically without duplicates while preserving unrelated events."""
    fstate = FrappeEmulatorState(
        site_fqdn="rec.erpnext.invalid",
        users={"k:s": ("cal-sync@rec.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@rec.invalid": {
                "company": "Recovery Co",
                "site_fqdn": "rec.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Recovery Co", "first_name": "Tara"}],
        leave_applications=[
            {
                "name": "LAP-REC-1",
                "employee": "EMP-1",
                "company": "Recovery Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-09-01",
                "to_date": "2026-09-02",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-rec",
        client_id="cid-rec",
        client_secret="csec-rec",
        account_email="pub@rec.invalid",
        account_subject="sub-rec",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal = _seed_calendar(
        gstate,
        calendar_id="people-rec@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@rec.invalid",
        publisher_email="pub@rec.invalid",
        reader_group="team@rec.invalid",
    )
    cal.events["unrelated-meeting"] = {
        "id": "unrelated-meeting",
        "etag": '"u-etag-1"',
        "status": "confirmed",
        "summary": "Board Review",
        "start": {"date": "2026-09-05"},
        "end": {"date": "2026-09-06"},
    }

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, _, _, _, _, ownership_key = _setup_company_fixture(
            tmp_path,
            company_key="recovery",
            site_fqdn="rec.erpnext.invalid",
            accounting_company="Recovery Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@rec.invalid",
            publisher_email="pub@rec.invalid",
            data_owner="admin@rec.invalid",
            timezone="UTC",
            erp_user="cal-sync@rec.invalid",
            erp_token="k:s",
            refresh_token="rt-rec",
            client_id="cid-rec",
            client_secret="csec-rec",
            enabled=True,
        )
        lkey = derive_logical_key(
            ownership_key,
            company_key="recovery",
            site_fqdn="rec.erpnext.invalid",
            accounting_company="Recovery Co",
            mapping_id="people_absences",
            calendar_id=cal.calendar_id,
            source_name="LAP-REC-1",
            segment_role=SegmentRole.FULL,
        )
        first_id = derive_provider_event_id(ownership_key, logical_key=lkey, incarnation=0)
        gstate.ambiguous_insert_once.add(first_id)
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert len(_active_events(cal)) == 2
        assert first_id in cal.events
        assert cal.events[first_id]["summary"] == "Tara away"
        assert cal.events["unrelated-meeting"]["summary"] == "Board Review"


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP6")
def test_provider_outage_isolates_sibling_mapping_and_surfaces_observable_redacted_alerts(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """Failing first mapping isolates healthy second mapping (with quota retry) and surfaces redacted alerts, API counts, and alert-delivery failure at the CLI boundary."""
    fstate = FrappeEmulatorState(
        site_fqdn="iso.erpnext.invalid",
        users={"k:s": ("cal-sync@iso.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@iso.invalid": {
                "company": "Iso Co",
                "site_fqdn": "iso.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Iso Co", "first_name": "SecretNameVal"}],
        leave_applications=[
            {
                "name": "LAP-ISO-1",
                "employee": "EMP-1",
                "company": "Iso Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-10-01",
                "to_date": "2026-10-01",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-iso-1",
        client_id="cid-iso",
        client_secret="csec-iso",
        account_email="pub@iso.invalid",
        account_subject="sub-iso",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal_down = _seed_calendar(
        gstate,
        calendar_id="down-cal@group.calendar.google.com",
        summary="People Down",
        timezone="UTC",
        data_owner="admin@iso.invalid",
        publisher_email="pub@iso.invalid",
        reader_group="ops@iso.invalid",
    )
    cal_ok = _seed_calendar(
        gstate,
        calendar_id="ok-cal@group.calendar.google.com",
        summary="People OK",
        timezone="UTC",
        data_owner="admin@iso.invalid",
        publisher_email="pub@iso.invalid",
        reader_group="team@iso.invalid",
    )
    gstate.outage_calendars.add(cal_down.calendar_id)
    gstate.quota_403_once.add(cal_ok.calendar_id)

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, _, result_file, _, _, _ = _setup_company_fixture(
            tmp_path,
            company_key="iso-co",
            site_fqdn="iso.erpnext.invalid",
            accounting_company="Iso Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal_ok.calendar_id,
            audience="people",
            reader_group="team@iso.invalid",
            publisher_email="pub@iso.invalid",
            data_owner="admin@iso.invalid",
            timezone="UTC",
            erp_user="cal-sync@iso.invalid",
            erp_token="k:s",
            refresh_token="rt-iso-1",
            client_id="cid-iso",
            client_secret="csec-iso",
            enabled=True,
            mappings_override=[
                {
                    "mapping_id": "ops_absences",
                    "kind": "approved_absence",
                    "enabled": True,
                    "destination": {
                        "calendar_id": cal_down.calendar_id,
                        "audience": "operations",
                        "ownership_mode": "owned",
                        "expected_data_owner": "admin@iso.invalid",
                        "expected_reader_groups": ["ops@iso.invalid"],
                        "expected_writer_accounts": ["pub@iso.invalid"],
                        "allowed_owner_accounts": ["admin@iso.invalid"],
                    },
                },
                {
                    "mapping_id": "people_absences",
                    "kind": "approved_absence",
                    "enabled": True,
                    "destination": {
                        "calendar_id": cal_ok.calendar_id,
                        "audience": "people",
                        "ownership_mode": "owned",
                        "expected_data_owner": "admin@iso.invalid",
                        "expected_reader_groups": ["team@iso.invalid"],
                        "expected_writer_accounts": ["pub@iso.invalid"],
                        "allowed_owner_accounts": ["admin@iso.invalid"],
                    },
                },
            ],
        )
        # Invoke real CLI with failing external alert binary so alert delivery failure is directly observable.
        exit_code = cli.main(
            [CommandName.RUN.value, "--emit-instrukt-alerts", "--alert-binary", "nonexistent-instrukt-alert-bin"],
            env=env,
        )
        captured = capsys.readouterr()

        # Transient OAuth token backend `server_error` MUST stay retryable TRANSIENT across all mappings (never `revoked`).
        gstate.outage_calendars.clear()
        gstate.oauth_refresh_server_error = True
        oauth_outage_exit = cli.main([CommandName.RUN.value], env=env)
        oauth_outage_captured = capsys.readouterr()
        gstate.oauth_refresh_server_error = False

    assert exit_code == int(ExitCode.TRANSIENT)
    assert oauth_outage_exit == int(ExitCode.TRANSIENT)
    oauth_summary = json.loads(oauth_outage_captured.out)
    assert oauth_summary["result"]["failure_class"] == FailureClass.TRANSIENT.value
    assert oauth_summary["result"]["retryable"] is True
    assert oauth_summary["auth_health"] != "revoked"
    assert len(_active_events(cal_ok)) == 1
    assert fstate.write_attempts == 0
    cli_summary = json.loads(captured.out)
    assert cli_summary["alert_delivery_errors"] == 1
    assert cli_summary["api_calls"]["source"] >= 1
    assert cli_summary["api_calls"]["oauth"] == 1
    assert cli_summary["api_calls"]["calendar"] >= 5
    # Normalize dynamic freshness timestamp for deterministic snapshot review.
    normalized_summary = dict(cli_summary)
    normalized_alerts = [{**a, "freshness": "<utc-timestamp>"} for a in cli_summary["alerts"]]
    normalized_summary["alerts"] = normalized_alerts
    assert normalized_summary == snapshot
    assert "alert_delivery_failed=true" in captured.err
    for forbidden in ("SecretNameVal", "rt-iso-1", "csec-iso", "k:s"):
        assert forbidden not in captured.out
        assert forbidden not in captured.err
        assert forbidden not in result_file.read_text(encoding="utf-8")


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP7")
def test_administrative_provisioning_separate_oauth_rotation_and_key_reencryption(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Administrative CLI drives discovery, adoption/creation, conflict-safe incremental ACL inventory, PKCE exchange, key rotation, and revocation separately from MCP."""
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-mcp",
        client_id="cid-mcp",
        client_secret="csec-mcp",
        account_email="pub@adm.invalid",
        account_subject="sub-pub",
        scopes=(GOOGLE_ADMIN_CALENDAR_SCOPE,),
        project_id="mcp-project",
    )
    gstate.register_grant(
        refresh_token="rt-admin",
        client_id="cid-admin",
        client_secret="csec-admin",
        account_email="admin@adm.invalid",
        account_subject="sub-admin",
        scopes=(GOOGLE_ADMIN_CALENDAR_SCOPE,),
        project_id="admin-project",
    )
    existing_cal = GoogleCalendarRecord(
        calendar_id="adopted-1@group.calendar.google.com",
        summary="Legacy Team Calendar",
        timezone="Europe/Amsterdam",
        data_owner="admin@adm.invalid",
        acls={
            "user:admin@adm.invalid": {
                "id": "user:admin@adm.invalid",
                "role": "owner",
                "scope": {"type": "user", "value": "admin@adm.invalid"},
            },
            "group:legacy-team@adm.invalid": {
                "id": "group:legacy-team@adm.invalid",
                "role": "reader",
                "scope": {"type": "group", "value": "legacy-team@adm.invalid"},
            },
            # Conflicting role for a different user to verify pre-validation stops before mutating ANY ACL.
            "user:conflict-pub@adm.invalid": {
                "id": "user:conflict-pub@adm.invalid",
                "role": "reader",
                "scope": {"type": "user", "value": "conflict-pub@adm.invalid"},
            },
        },
    )
    gstate.calendars[existing_cal.calendar_id] = existing_cal
    gstate.calendar_lists["admin@adm.invalid"] = {existing_cal.calendar_id}

    with run_google_emulator(gstate) as google_url:
        admin_key = generate_key()
        admin_key_file = tmp_path / "admin.key"
        atomic_write_private_file(admin_key_file, admin_key.hex().encode("ascii"))
        admin_grant_file = tmp_path / "admin-grant.json"
        _write_json(
            admin_grant_file,
            encrypt_grant_envelope(
                {
                    "account_email": "admin@adm.invalid",
                    "account_subject": "sub-admin",
                    "client_id": "cid-admin",
                    "client_secret": "csec-admin",
                    "refresh_token": "rt-admin",
                    "scopes": [GOOGLE_ADMIN_CALENDAR_SCOPE],
                    "token_uri": f"{google_url}/oauth2/token",
                },
                key=admin_key,
                context=EnvelopeContext(
                    company_key="adm",
                    app_id=PACKAGE_NAME,
                    account_id="admin@adm.invalid",
                    client_id="cid-admin",
                ),
            ),
        )
        common_admin_args = [
            "--admin-grant-file",
            str(admin_grant_file),
            "--company-key",
            "adm",
            "--expected-admin-account",
            "admin@adm.invalid",
            "--api-base-url",
            f"{google_url}/calendar/v3",
            "--token-url",
            f"{google_url}/oauth2/token",
            "--envelope-key-file",
            str(admin_key_file),
        ]

        # 1. Discover existing calendar via admin CLI and verify per-caller API counts are surfaced.
        assert admin_cli.main(["discover", *common_admin_args], env=SYNTHETIC_ADMIN_ENV) == int(ExitCode.OK)
        discovered_out = json.loads(capsys.readouterr().out)
        assert [c["calendar_id"] for c in discovered_out["calendars"]] == [existing_cal.calendar_id]
        assert discovered_out["api_calls"]["admin"] >= 1
        assert discovered_out["api_calls"]["oauth"] == 1

        # 2a. Mixed-identity adoption (non-synthetic admin credential holder with synthetic destination owner) MUST refuse loopback before credential use.
        assert admin_cli.main(
            [
                "adopt",
                "--admin-grant-file",
                str(admin_grant_file),
                "--company-key",
                "adm",
                "--expected-admin-account",
                "real-admin@example.com",
                "--api-base-url",
                f"{google_url}/calendar/v3",
                "--token-url",
                f"{google_url}/oauth2/token",
                "--envelope-key-file",
                str(admin_key_file),
                "--calendar-id",
                existing_cal.calendar_id,
                "--expected-data-owner",
                "admin@adm.invalid",
                "--expected-timezone",
                "Europe/Amsterdam",
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.CONFIG_ERROR)
        mixed_err = json.loads(capsys.readouterr().err)
        assert mixed_err["api_calls"] == {"admin": 0, "oauth": 0}

        # 2b. Adopt existing calendar via admin CLI with synthetic admin identity.
        assert admin_cli.main(
            [
                "adopt",
                *common_admin_args,
                "--calendar-id",
                existing_cal.calendar_id,
                "--expected-data-owner",
                "admin@adm.invalid",
                "--expected-timezone",
                "Europe/Amsterdam",
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        adopted_out = json.loads(capsys.readouterr().out)
        assert adopted_out["calendar_id"] == existing_cal.calendar_id

        # 3a. Role conflict on a later rule MUST fail BEFORE inserting earlier reader group (zero orphaned grants!), and error JSON includes api_calls.
        inventory_file = tmp_path / "managed-acls.json"
        assert admin_cli.main(
            [
                "sync-acl",
                *common_admin_args,
                "--calendar-id",
                existing_cal.calendar_id,
                "--reader-group",
                "should-not-be-orphaned@adm.invalid",
                "--writer-account",
                "conflict-pub@adm.invalid",
                "--inventory-file",
                str(inventory_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.CONFIG_ERROR)
        conflict_err = json.loads(capsys.readouterr().err)
        assert conflict_err["api_calls"]["admin"] >= 1
        assert "group:should-not-be-orphaned@adm.invalid" not in existing_cal.acls

        # 3a2. Mid-batch provider failure after first grant succeeds MUST durably record confirmed grant in inventory!
        gstate.fail_acl_insert_on_scope.add("user:pub@adm.invalid")
        assert admin_cli.main(
            [
                "sync-acl",
                *common_admin_args,
                "--calendar-id",
                existing_cal.calendar_id,
                "--reader-group",
                "extra-group@adm.invalid",
                "--writer-account",
                "pub@adm.invalid",
                "--inventory-file",
                str(inventory_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.TRANSIENT)
        partial_err = json.loads(capsys.readouterr().err)
        assert partial_err["api_calls"]["admin"] >= 2
        partial_inv = json.loads(inventory_file.read_text(encoding="utf-8"))
        assert {g["rule_id"] for g in partial_inv[existing_cal.calendar_id]} == {"group:extra-group@adm.invalid"}

        # 3b. Missing inventory file MUST fail closed on revoke-acl (never claim empty success).
        assert admin_cli.main(
            [
                "revoke-acl",
                *common_admin_args,
                "--calendar-id",
                existing_cal.calendar_id,
                "--inventory-file",
                str(tmp_path / "nonexistent-inventory.json"),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.CONFIG_ERROR)
        _ = capsys.readouterr()

        # 3c. Retry sync-acl completes remaining writer grant while preserving prior recorded grant in inventory; revoke-acl skips externally modified grants.
        assert admin_cli.main(
            [
                "sync-acl",
                *common_admin_args,
                "--calendar-id",
                existing_cal.calendar_id,
                "--reader-group",
                "legacy-team@adm.invalid",
                "--reader-group",
                "extra-group@adm.invalid",
                "--writer-account",
                "pub@adm.invalid",
                "--inventory-file",
                str(inventory_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        _ = capsys.readouterr()
        full_inv = json.loads(inventory_file.read_text(encoding="utf-8"))
        assert {g["rule_id"] for g in full_inv[existing_cal.calendar_id]} == {
            "group:extra-group@adm.invalid",
            "user:pub@adm.invalid",
        }

        existing_cal.acls["group:extra-group@adm.invalid"]["role"] = "writer"
        assert admin_cli.main(
            [
                "revoke-acl",
                *common_admin_args,
                "--calendar-id",
                existing_cal.calendar_id,
                "--inventory-file",
                str(inventory_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        revoke_acl_out = json.loads(capsys.readouterr().out)
        assert revoke_acl_out["revoked"] == ["user:pub@adm.invalid"]
        assert revoke_acl_out["skipped_changed"] == ["group:extra-group@adm.invalid"]
        assert "group:legacy-team@adm.invalid" in existing_cal.acls
        assert "group:extra-group@adm.invalid" in existing_cal.acls
        assert "user:pub@adm.invalid" not in existing_cal.acls

        # 4. Create new calendar and sync ACLs via admin CLI.
        assert admin_cli.main(
            [
                "create",
                *common_admin_args,
                "--summary",
                "People Absences",
                "--timezone",
                "Europe/Amsterdam",
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        created_cal_id = json.loads(capsys.readouterr().out)["calendar_id"]
        assert admin_cli.main(
            [
                "sync-acl",
                *common_admin_args,
                "--calendar-id",
                created_cal_id,
                "--reader-group",
                "team@adm.invalid",
                "--writer-account",
                "pub@adm.invalid",
                "--inventory-file",
                str(inventory_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        _ = capsys.readouterr()

        # 5. Interactive PKCE S256 offline OAuth enrollment via google-auth-oauthlib Flow with file-based secrets.
        pkce_state_file = tmp_path / "pkce-state.json"
        assert admin_cli.main(
            [
                "authorize-url",
                "--client-id",
                "cid-pub",
                "--redirect-uri",
                "http://127.0.0.1:8765/callback",
                "--mode",
                "adopted",
                "--state-output-file",
                str(pkce_state_file),
                "--login-hint",
                "pub@adm.invalid",
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        auth_stdout = capsys.readouterr().out
        auth_out = json.loads(auth_stdout)
        pkce_state = json.loads(pkce_state_file.read_text(encoding="utf-8"))
        assert pkce_state["code_verifier"] not in auth_stdout
        parsed_auth = urlsplit(auth_out["authorization_url"])
        auth_qs = parse_qs(parsed_auth.query)
        assert auth_qs["access_type"] == ["offline"]
        assert auth_qs["code_challenge_method"] == ["S256"]
        assert auth_qs["state"] == [pkce_state["state"]]
        assert set(DEFAULT_ADOPTED_SCOPES).issubset(set(auth_qs["scope"][0].split()))

        gstate.auth_codes["code-1"] = {
            "client_id": "cid-pub",
            "code_challenge": auth_qs["code_challenge"][0],
            "account_email": "pub@adm.invalid",
            "account_subject": "sub-pub",
            "scopes": list(DEFAULT_ADOPTED_SCOPES),
            "project_id": "publisher-project",
        }
        secret_file = tmp_path / "client.secret"
        code_file = tmp_path / "auth.code"
        pub_key_v1 = generate_key()
        pub_key_v1_file = tmp_path / "pub-v1.key"
        atomic_write_private_file(secret_file, b"csec-pub")
        atomic_write_private_file(code_file, b"code-1")
        atomic_write_private_file(pub_key_v1_file, pub_key_v1.hex().encode("ascii"))
        pub_grant_out = tmp_path / "pub-grant.json"

        # Mismatched OAuth state fails closed before consuming code.
        assert admin_cli.main(
            [
                "exchange-code",
                "--token-url",
                f"{google_url}/oauth2/token",
                "--userinfo-url",
                f"{google_url}/oauth2/userinfo",
                "--client-id",
                "cid-pub",
                "--client-secret-file",
                str(secret_file),
                "--code-file",
                str(code_file),
                "--pkce-state-file",
                str(pkce_state_file),
                "--received-state",
                "wrong-state",
                "--expected-account",
                "pub@adm.invalid",
                "--company-key",
                "adm",
                "--output-file",
                str(pub_grant_out),
                "--envelope-key-file",
                str(pub_key_v1_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.AUTH_ERROR)
        _ = capsys.readouterr()

        # Non-.invalid account MUST be refused loopback endpoints even when synthetic env opt-in is set.
        assert admin_cli.main(
            [
                "exchange-code",
                "--token-url",
                f"{google_url}/oauth2/token",
                "--userinfo-url",
                f"{google_url}/oauth2/userinfo",
                "--client-id",
                "cid-pub",
                "--client-secret-file",
                str(secret_file),
                "--code-file",
                str(code_file),
                "--pkce-state-file",
                str(pkce_state_file),
                "--received-state",
                pkce_state["state"],
                "--expected-account",
                "real-account@example.com",
                "--company-key",
                "adm",
                "--output-file",
                str(pub_grant_out),
                "--envelope-key-file",
                str(pub_key_v1_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.CONFIG_ERROR)
        _ = capsys.readouterr()

        # Granular-consent partial grant (missing calendar scope) produces clean typed CLI failure (no traceback, no grant file).
        gstate.auth_codes["code-partial"] = {
            "client_id": "cid-pub",
            "code_challenge": auth_qs["code_challenge"][0],
            "account_email": "pub@adm.invalid",
            "account_subject": "sub-pub",
            "scopes": [GOOGLE_OPENID_SCOPE, GOOGLE_EMAIL_SCOPE],
            "project_id": "publisher-project",
        }
        partial_code_file = tmp_path / "partial.code"
        atomic_write_private_file(partial_code_file, b"code-partial")
        assert admin_cli.main(
            [
                "exchange-code",
                "--token-url",
                f"{google_url}/oauth2/token",
                "--userinfo-url",
                f"{google_url}/oauth2/userinfo",
                "--client-id",
                "cid-pub",
                "--client-secret-file",
                str(secret_file),
                "--code-file",
                str(partial_code_file),
                "--pkce-state-file",
                str(pkce_state_file),
                "--received-state",
                pkce_state["state"],
                "--expected-account",
                "pub@adm.invalid",
                "--company-key",
                "adm",
                "--output-file",
                str(pub_grant_out),
                "--envelope-key-file",
                str(pub_key_v1_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.CONFIG_ERROR)
        partial_scope_err = json.loads(capsys.readouterr().err)
        assert partial_scope_err["failure_class"] == FailureClass.PERMISSION_ERROR.value
        assert partial_scope_err["api_calls"]["oauth"] == 1
        assert not pub_grant_out.exists()

        # Rejected authorization code (OAuth2Error) produces clean typed AUTH_ERROR without unhandled traceback.
        bad_code_file = tmp_path / "bad.code"
        atomic_write_private_file(bad_code_file, b"code-does-not-exist")
        assert admin_cli.main(
            [
                "exchange-code",
                "--token-url",
                f"{google_url}/oauth2/token",
                "--userinfo-url",
                f"{google_url}/oauth2/userinfo",
                "--client-id",
                "cid-pub",
                "--client-secret-file",
                str(secret_file),
                "--code-file",
                str(bad_code_file),
                "--pkce-state-file",
                str(pkce_state_file),
                "--received-state",
                pkce_state["state"],
                "--expected-account",
                "pub@adm.invalid",
                "--company-key",
                "adm",
                "--output-file",
                str(pub_grant_out),
                "--envelope-key-file",
                str(pub_key_v1_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.AUTH_ERROR)
        bad_code_err = json.loads(capsys.readouterr().err)
        assert bad_code_err["failure_class"] == FailureClass.AUTH_ERROR.value
        assert bad_code_err["api_calls"]["oauth"] == 1

        # HTTP 302 redirect on token exchange is refused at transport level before consuming code-1.
        gstate.oauth_token_redirect_once = True
        assert admin_cli.main(
            [
                "exchange-code",
                "--token-url",
                f"{google_url}/oauth2/token",
                "--userinfo-url",
                f"{google_url}/oauth2/userinfo",
                "--client-id",
                "cid-pub",
                "--client-secret-file",
                str(secret_file),
                "--code-file",
                str(code_file),
                "--pkce-state-file",
                str(pkce_state_file),
                "--received-state",
                pkce_state["state"],
                "--expected-account",
                "pub@adm.invalid",
                "--company-key",
                "adm",
                "--output-file",
                str(pub_grant_out),
                "--envelope-key-file",
                str(pub_key_v1_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.AUTH_ERROR)
        redirect_err = json.loads(capsys.readouterr().err)
        assert redirect_err["failure_class"] == FailureClass.AUTH_ERROR.value
        assert redirect_err["api_calls"]["oauth"] == 1

        # Valid exchange stores encrypted offline grant.
        assert admin_cli.main(
            [
                "exchange-code",
                "--token-url",
                f"{google_url}/oauth2/token",
                "--userinfo-url",
                f"{google_url}/oauth2/userinfo",
                "--client-id",
                "cid-pub",
                "--client-secret-file",
                str(secret_file),
                "--code-file",
                str(code_file),
                "--pkce-state-file",
                str(pkce_state_file),
                "--received-state",
                pkce_state["state"],
                "--expected-account",
                "pub@adm.invalid",
                "--company-key",
                "adm",
                "--output-file",
                str(pub_grant_out),
                "--envelope-key-file",
                str(pub_key_v1_file),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        exchanged = json.loads(capsys.readouterr().out)
        assert exchanged["encrypted"] is True
        assert exchanged["api_calls"]["oauth"] == 2

        # 6. Rotate envelope key via runtime CLI, verify new key authenticates `check`, and test revocation.
        fstate = FrappeEmulatorState(
            site_fqdn="adm.erpnext.invalid",
            users={"k:s": ("cal-sync@adm.invalid", {ERP_ROLE})},
            bindings={
                "cal-sync@adm.invalid": {
                    "company": "Adm Co",
                    "site_fqdn": "adm.erpnext.invalid",
                    "display_name_field": "first_name",
                }
            },
        )
        with run_frappe_emulator(fstate) as erp_url:
            env, _, _, _, _, _, _ = _setup_company_fixture(
                tmp_path / "runtime",
                company_key="adm",
                site_fqdn="adm.erpnext.invalid",
                accounting_company="Adm Co",
                erp_url=erp_url,
                google_url=google_url,
                calendar_id=created_cal_id,
                audience="people",
                reader_group="team@adm.invalid",
                publisher_email="pub@adm.invalid",
                data_owner="admin@adm.invalid",
                timezone="Europe/Amsterdam",
                erp_user="cal-sync@adm.invalid",
                erp_token="k:s",
                refresh_token="placeholder",
                client_id="cid-pub",
                client_secret="csec-pub",
                enabled=True,
                encrypt_grant=True,
            )
            grant_path = Path(env["INSTRUKT_APP_CREDENTIALS_DIR"]) / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
            grant_path.write_text(pub_grant_out.read_text(encoding="utf-8"), encoding="utf-8")
            env["ERPNEXT_CALENDAR_PUBLISHER_KEY_FILE"] = str(pub_key_v1_file)

            new_key = generate_key()
            new_key_file = tmp_path / "pub-v2.key"
            atomic_write_private_file(new_key_file, new_key.hex().encode("ascii"))
            assert cli.main(
                [CommandName.ROTATE_KEY.value, "--new-envelope-key-file", str(new_key_file)],
                env=env,
            ) == int(ExitCode.OK)
            env["ERPNEXT_CALENDAR_PUBLISHER_KEY_FILE"] = str(new_key_file)
            assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.OK)

            decrypted = decrypt_grant_envelope(
                json.loads(grant_path.read_text(encoding="utf-8")),
                key=new_key,
                expected_context=EnvelopeContext(
                    company_key="adm",
                    app_id=PACKAGE_NAME,
                    account_id="pub@adm.invalid",
                    client_id="cid-pub",
                ),
            )
            issued_refresh = str(decrypted["refresh_token"])

            gstate.revocation_400_tokens.add(issued_refresh)
            assert admin_cli.main(
                [
                    "revoke",
                    "--grant-file",
                    str(grant_path),
                    "--company-key",
                    "adm",
                    "--expected-account",
                    "pub@adm.invalid",
                    "--revoke-url",
                    f"{google_url}/oauth2/revoke",
                    "--token-url",
                    f"{google_url}/oauth2/token",
                    "--envelope-key-file",
                    str(new_key_file),
                ],
                env=SYNTHETIC_ADMIN_ENV,
            ) == int(ExitCode.AUTH_ERROR)
            gstate.revocation_400_tokens.remove(issued_refresh)

            assert admin_cli.main(
                [
                    "revoke",
                    "--grant-file",
                    str(grant_path),
                    "--company-key",
                    "adm",
                    "--expected-account",
                    "pub@adm.invalid",
                    "--revoke-url",
                    f"{google_url}/oauth2/revoke",
                    "--token-url",
                    f"{google_url}/oauth2/token",
                    "--envelope-key-file",
                    str(new_key_file),
                ],
                env=SYNTHETIC_ADMIN_ENV,
            ) == int(ExitCode.OK)
            assert gstate.refresh_tokens[issued_refresh]["revoked"] is True
            assert gstate.refresh_tokens["rt-mcp"]["revoked"] is False


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP8")
def test_safe_retirement_cleanup_preserves_unrelated_entries_and_adopted_calendar_and_records_backlog(
    tmp_path: Path,
) -> None:
    """Authorized cleanup removes only publisher-owned entries, preserves adopted calendars/unrelated events, and records unresolved_cleanup on failure."""
    fstate = FrappeEmulatorState(
        site_fqdn="ret.erpnext.invalid",
        users={"k:s": ("cal-sync@ret.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@ret.invalid": {
                "company": "Retire Co",
                "site_fqdn": "ret.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Retire Co", "first_name": "Nils"}],
        leave_applications=[
            {
                "name": "LAP-RET-1",
                "employee": "EMP-1",
                "company": "Retire Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-11-01",
                "to_date": "2026-11-02",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-ret",
        client_id="cid-ret",
        client_secret="csec-ret",
        account_email="pub@ret.invalid",
        account_subject="sub-ret",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    adopted_cal = _seed_calendar(
        gstate,
        calendar_id="adopted-ret@group.calendar.google.com",
        summary="Adopted Shared",
        timezone="UTC",
        data_owner="owner@ret.invalid",
        publisher_email="pub@ret.invalid",
        reader_group="team@ret.invalid",
    )
    adopted_cal.events["manual-holiday"] = {
        "id": "manual-holiday",
        "etag": '"h-1"',
        "status": "confirmed",
        "summary": "Company Retreat",
        "start": {"date": "2026-11-10"},
        "end": {"date": "2026-11-12"},
    }

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, state_dir, result_file, _, _, _ = _setup_company_fixture(
            tmp_path,
            company_key="retire-co",
            site_fqdn="ret.erpnext.invalid",
            accounting_company="Retire Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=adopted_cal.calendar_id,
            audience="people",
            reader_group="team@ret.invalid",
            publisher_email="pub@ret.invalid",
            data_owner="owner@ret.invalid",
            timezone="UTC",
            erp_user="cal-sync@ret.invalid",
            erp_token="k:s",
            refresh_token="rt-ret",
            client_id="cid-ret",
            client_secret="csec-ret",
            enabled=True,
            ownership_mode=CalendarOwnershipMode.ADOPTED,
        )
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert len(_active_events(adopted_cal)) == 2

        assert cli.main([CommandName.CLEANUP.value, "--dry-run"], env=env) == int(ExitCode.OK)
        assert len(_active_events(adopted_cal)) == 2

        assert cli.main([CommandName.CLEANUP.value], env=env) == int(ExitCode.OK)
        assert adopted_cal.calendar_id in gstate.calendars
        assert [ev["id"] for ev in _active_events(adopted_cal)] == ["manual-holiday"]
        assert json.loads((state_dir / STATE_FILENAME).read_text(encoding="utf-8"))["unresolved_cleanup"] == []

        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        gstate.outage_calendars.add(adopted_cal.calendar_id)
        assert cli.main([CommandName.CLEANUP.value], env=env) == int(ExitCode.TRANSIENT)
        assert json.loads((state_dir / STATE_FILENAME).read_text(encoding="utf-8"))["unresolved_cleanup"] == [
            "people_absences"
        ]
        gstate.outage_calendars.clear()

        gstate.refresh_tokens["rt-ret"]["revoked"] = True
        assert cli.main([CommandName.CLEANUP.value], env=env) == int(ExitCode.AUTH_ERROR)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.AUTH_ERROR.value
        assert json.loads((state_dir / STATE_FILENAME).read_text(encoding="utf-8"))["unresolved_cleanup"] == [
            "people_absences"
        ]


def _install_verified_release_in_isolated_venv(archive_path: Path, *, dest_root: Path) -> Path:
    """Extract a verified wheelhouse .tar.gz and install it offline with --require-hashes into a clean venv."""
    extract_dir = dest_root / "release"
    venv_dir = dest_root / "venv"
    extract_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, mode="r:gz") as tar:
        tar.extractall(path=extract_dir, filter="data")

    subprocess.run(
        ["uv", "venv", "--seed", "--python", sys.executable, str(venv_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    pip_bin = venv_dir / "bin" / "pip"
    subprocess.run(
        [
            str(pip_bin),
            "install",
            "--no-index",
            "--find-links",
            str(extract_dir / "wheels"),
            "--require-hashes",
            "--only-binary=:all:",
            "-r",
            str(extract_dir / "requirements.txt"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    entrypoint = venv_dir / "bin" / PACKAGE_NAME
    assert entrypoint.is_file()
    return entrypoint


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP9")
def test_unchanged_verified_release_operates_across_two_isolated_synthetic_companies(
    tmp_path: Path,
    snapshot: SnapshotAssertion,
) -> None:
    """Cache-independent wheelhouse verification rejects incomplete bundles, and the verified archive runs check/preview/run in two isolated venvs."""
    pkg_src = REPO_ROOT / "apps" / "calendar_publisher"

    # Dependency-incomplete archive (primary wheel alone) MUST be rejected by verify_release_bundle.
    primary_only = build_package_wheel(pkg_src, tmp_path / "incomplete-whl")
    incomplete_archive = tmp_path / "dist" / "incomplete.tar.gz"
    incomplete_built = build_release_bundle(output_archive=incomplete_archive, wheels=(primary_only,))
    with pytest.raises(ConfigValidationError, match="incomplete"):
        verify_release_bundle(incomplete_archive, expected_sha256=incomplete_built.sha256)

    # Complete wheelhouse built cleanly via Flit passes verification and reproduces identical gzip bytes/digest.
    archive_path = tmp_path / "dist" / f"{PACKAGE_NAME}-{PACKAGE_VERSION}.tar.gz"
    built = build_wheelhouse_release(
        package_source_dir=pkg_src,
        output_archive=archive_path,
        include_installed_dependencies=True,
    )
    rebuilt_path = tmp_path / "dist-rebuild" / f"{PACKAGE_NAME}-{PACKAGE_VERSION}-copy.tar.gz"
    rebuilt = build_wheelhouse_release(
        package_source_dir=pkg_src,
        output_archive=rebuilt_path,
        include_installed_dependencies=True,
    )
    assert rebuilt.sha256 == built.sha256
    assert rebuilt_path.read_bytes() == archive_path.read_bytes()
    verified = verify_release_bundle(archive_path, expected_sha256=built.sha256)
    assert verified.package == PACKAGE_NAME
    assert verified.version == PACKAGE_VERSION

    # Tampered archives MUST be rejected: (a) primary distribution omitted from requirements.txt, (b) mismatched pin/hash binding.
    def _rewrite_requirements(src_archive: Path, dst_archive: Path, transform: object) -> str:
        with tarfile.open(src_archive, "r:gz") as src_tar, tarfile.open(dst_archive, "w:gz") as dst_tar:
            for member in src_tar.getmembers():
                extracted = src_tar.extractfile(member)
                payload = extracted.read() if extracted is not None else b""
                if member.name == "requirements.txt" and callable(transform):
                    payload = str(transform(payload.decode("utf-8"))).encode("utf-8")
                info = tarfile.TarInfo(name=member.name)
                info.size = len(payload)
                info.mode = 0o644
                dst_tar.addfile(info, io.BytesIO(payload))
        return sha256_file(dst_archive)

    omitted_primary = tmp_path / "dist" / "omitted-primary.tar.gz"
    omitted_sha = _rewrite_requirements(
        archive_path,
        omitted_primary,
        lambda txt: "\n".join(line for line in txt.splitlines() if PACKAGE_NAME not in line.lower()) + "\n",
    )
    with pytest.raises(ConfigValidationError, match="does not pin primary distribution"):
        verify_release_bundle(omitted_primary, expected_sha256=omitted_sha)

    wrong_pin = tmp_path / "dist" / "wrong-pin.tar.gz"
    wrong_pin_sha = _rewrite_requirements(
        archive_path,
        wrong_pin,
        lambda txt: txt.replace("cryptography==51.0.1", "cryptography==50.0.0"),
    )
    with pytest.raises(ConfigValidationError, match="mismatched wheel"):
        verify_release_bundle(wrong_pin, expected_sha256=wrong_pin_sha)

    alpha_bin = _install_verified_release_in_isolated_venv(archive_path, dest_root=tmp_path / "install_alpha")
    beta_bin = _install_verified_release_in_isolated_venv(archive_path, dest_root=tmp_path / "install_beta")

    alpha_erp = FrappeEmulatorState(
        site_fqdn="alpha.erpnext.invalid",
        users={"ka:sa": ("sync@alpha.invalid", {ERP_ROLE})},
        bindings={
            "sync@alpha.invalid": {
                "company": "Alpha Solar",
                "site_fqdn": "alpha.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-A", "company": "Alpha Solar", "first_name": "Ines"}],
        leave_applications=[
            {
                "name": "LAP-A1",
                "employee": "EMP-A",
                "company": "Alpha Solar",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-06-15",
                "to_date": "2026-06-16",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    beta_erp = FrappeEmulatorState(
        site_fqdn="beta.erpnext.invalid",
        users={"kb:sb": ("sync@beta.invalid", {ERP_ROLE})},
        bindings={
            "sync@beta.invalid": {
                "company": "Beta Wind LLC",
                "site_fqdn": "beta.erpnext.invalid",
                "display_name_field": "preferred_name",
            }
        },
        employees=[{"name": "EMP-B", "company": "Beta Wind LLC", "preferred_name": "Devon"}],
        leave_applications=[
            {
                "name": "LAP-B1",
                "employee": "EMP-B",
                "company": "Beta Wind LLC",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-06-18",
                "to_date": "2026-06-18",
                "half_day": 1,
                "half_day_date": "2026-06-18",
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-alpha",
        client_id="cid-alpha",
        client_secret="csec-alpha",
        account_email="pub@alpha.invalid",
        account_subject="sub-alpha",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    gstate.register_grant(
        refresh_token="rt-beta",
        client_id="cid-beta",
        client_secret="csec-beta",
        account_email="pub@beta.invalid",
        account_subject="sub-beta",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal_alpha = _seed_calendar(
        gstate,
        calendar_id="alpha-people@group.calendar.google.com",
        summary="Alpha People",
        timezone="Europe/Lisbon",
        data_owner="admin@alpha.invalid",
        publisher_email="pub@alpha.invalid",
        reader_group="crew@alpha.invalid",
    )
    cal_beta = _seed_calendar(
        gstate,
        calendar_id="beta-staff@group.calendar.google.com",
        summary="Beta Staff",
        timezone="America/New_York",
        data_owner="admin@beta.invalid",
        publisher_email="pub@beta.invalid",
        reader_group="all@beta.invalid",
    )

    def _run_isolated(
        binary: Path, cmd: str, env_vars: Mapping[str, str], workdir: Path
    ) -> subprocess.CompletedProcess[str]:
        scrubbed_env = {
            "PATH": str(binary.parent),
            "LC_ALL": "C.UTF-8",
            **env_vars,
        }
        return subprocess.run(
            [str(binary), cmd],
            cwd=str(workdir),
            env=scrubbed_env,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )

    with (
        run_frappe_emulator(alpha_erp) as alpha_url,
        run_frappe_emulator(beta_erp) as beta_url,
        run_google_emulator(gstate) as google_url,
    ):
        alpha_dir = tmp_path / "alpha"
        beta_dir = tmp_path / "beta"
        env_a, _, _, _, _, _, _ = _setup_company_fixture(
            alpha_dir,
            company_key="alpha",
            site_fqdn="alpha.erpnext.invalid",
            accounting_company="Alpha Solar",
            erp_url=alpha_url,
            google_url=google_url,
            calendar_id=cal_alpha.calendar_id,
            audience="crew",
            reader_group="crew@alpha.invalid",
            publisher_email="pub@alpha.invalid",
            data_owner="admin@alpha.invalid",
            timezone="Europe/Lisbon",
            erp_user="sync@alpha.invalid",
            erp_token="ka:sa",
            refresh_token="rt-alpha",
            client_id="cid-alpha",
            client_secret="csec-alpha",
            enabled=True,
            away_label=AwayLabel.OUT_OF_OFFICE,
        )
        env_b, _, _, _, _, _, _ = _setup_company_fixture(
            beta_dir,
            company_key="beta",
            site_fqdn="beta.erpnext.invalid",
            accounting_company="Beta Wind LLC",
            erp_url=beta_url,
            google_url=google_url,
            calendar_id=cal_beta.calendar_id,
            audience="staff",
            reader_group="all@beta.invalid",
            publisher_email="pub@beta.invalid",
            data_owner="admin@beta.invalid",
            timezone="America/New_York",
            erp_user="sync@beta.invalid",
            erp_token="kb:sb",
            refresh_token="rt-beta",
            client_id="cid-beta",
            client_secret="csec-beta",
            expected_display_name_field="preferred_name",
            enabled=True,
            partial_day_label=PartialDayLabel.PARTIAL_DAY_OFF,
        )

        assert _run_isolated(alpha_bin, CommandName.CHECK.value, env_a, alpha_dir).returncode == int(ExitCode.OK)
        assert _run_isolated(beta_bin, CommandName.CHECK.value, env_b, beta_dir).returncode == int(ExitCode.OK)

        prev_a = _run_isolated(alpha_bin, CommandName.PREVIEW.value, env_a, alpha_dir)
        prev_b = _run_isolated(beta_bin, CommandName.PREVIEW.value, env_b, beta_dir)
        assert prev_a.returncode == int(ExitCode.OK)
        assert prev_b.returncode == int(ExitCode.OK)
        assert "api_calls source=" in prev_a.stderr and "api_calls source=" in prev_b.stderr
        assert {"alpha": prev_a.stdout.rstrip("\n"), "beta": prev_b.stdout.rstrip("\n")} == snapshot
        assert _active_events(cal_alpha) == [] and _active_events(cal_beta) == []

        assert _run_isolated(alpha_bin, CommandName.RUN.value, env_a, alpha_dir).returncode == int(ExitCode.OK)
        assert _run_isolated(beta_bin, CommandName.RUN.value, env_b, beta_dir).returncode == int(ExitCode.OK)

    alpha_events = _active_events(cal_alpha)
    beta_events = _active_events(cal_beta)
    assert [(e["summary"], e["start"], e["end"]) for e in alpha_events] == [
        ("Ines out of office", {"date": "2026-06-15"}, {"date": "2026-06-17"})
    ]
    assert [(e["summary"], e["start"], e["end"]) for e in beta_events] == [
        ("Devon partial day off", {"date": "2026-06-18"}, {"date": "2026-06-19"})
    ]


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP10")
def test_synthetic_audience_lifecycle_enrollment_visibility_role_change_and_offboarding(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """Admin-provisioned audiences enforce subscription scopes, reader visibility masking, distinct desktop/mobile surfaces, role gain/loss, and offboarding."""
    fstate = FrappeEmulatorState(
        site_fqdn="aud.erpnext.invalid",
        users={"k:s": ("cal-sync@aud.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@aud.invalid": {
                "company": "Audience Co",
                "site_fqdn": "aud.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Audience Co", "first_name": "Clara"}],
        leave_applications=[
            {
                "name": "LAP-AUD-1",
                "employee": "EMP-1",
                "company": "Audience Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-12-01",
                "to_date": "2026-12-02",
                "half_day": 0,
                "half_day_date": None,
                "description": "Private surgery",
                "leave_type": "Medical Leave",
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-aud",
        client_id="cid-aud",
        client_secret="csec-aud",
        account_email="pub@aud.invalid",
        account_subject="sub-aud",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    gstate.register_grant(
        refresh_token="rt-aud-admin",
        client_id="cid-aud-admin",
        client_secret="csec-aud-admin",
        account_email="admin@aud.invalid",
        account_subject="sub-admin",
        scopes=(GOOGLE_ADMIN_CALENDAR_SCOPE,),
    )
    gstate.issue_member_token(
        token="member-readonly-only",
        email="worker@aud.invalid",
        scopes=("https://www.googleapis.com/auth/calendar.readonly",),
    )
    gstate.issue_member_token(token="member-tok-1", email="worker@aud.invalid")

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        admin_key = generate_key()
        admin_key_file = tmp_path / "admin.key"
        atomic_write_private_file(admin_key_file, admin_key.hex().encode("ascii"))
        admin_grant_file = tmp_path / "admin-grant.json"
        _write_json(
            admin_grant_file,
            encrypt_grant_envelope(
                {
                    "account_email": "admin@aud.invalid",
                    "account_subject": "sub-admin",
                    "client_id": "cid-aud-admin",
                    "client_secret": "csec-aud-admin",
                    "refresh_token": "rt-aud-admin",
                    "scopes": [GOOGLE_ADMIN_CALENDAR_SCOPE],
                    "token_uri": f"{google_url}/oauth2/token",
                },
                key=admin_key,
                context=EnvelopeContext(
                    company_key="aud-co",
                    app_id=PACKAGE_NAME,
                    account_id="admin@aud.invalid",
                    client_id="cid-aud-admin",
                ),
            ),
        )
        admin_args = [
            "--admin-grant-file",
            str(admin_grant_file),
            "--company-key",
            "aud-co",
            "--expected-admin-account",
            "admin@aud.invalid",
            "--api-base-url",
            f"{google_url}/calendar/v3",
            "--token-url",
            f"{google_url}/oauth2/token",
            "--envelope-key-file",
            str(admin_key_file),
        ]
        assert admin_cli.main(
            ["create", *admin_args, "--summary", "People", "--timezone", "UTC"],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        people_cal_id = json.loads(capsys.readouterr().out)["calendar_id"]
        assert admin_cli.main(
            ["create", *admin_args, "--summary", "Management", "--timezone", "UTC"],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        mgmt_cal_id = json.loads(capsys.readouterr().out)["calendar_id"]

        aud_inventory = tmp_path / "aud-managed-acls.json"
        assert admin_cli.main(
            [
                "sync-acl",
                *admin_args,
                "--calendar-id",
                people_cal_id,
                "--reader-group",
                "people-group@aud.invalid",
                "--writer-account",
                "pub@aud.invalid",
                "--inventory-file",
                str(aud_inventory),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        assert admin_cli.main(
            [
                "sync-acl",
                *admin_args,
                "--calendar-id",
                mgmt_cal_id,
                "--reader-group",
                "mgmt-group@aud.invalid",
                "--writer-account",
                "pub@aud.invalid",
                "--inventory-file",
                str(aud_inventory),
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        _ = capsys.readouterr()

        env, _, _, _, _, _, ownership_key = _setup_company_fixture(
            tmp_path / "pub",
            company_key="aud-co",
            site_fqdn="aud.erpnext.invalid",
            accounting_company="Audience Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=people_cal_id,
            audience="people",
            reader_group="people-group@aud.invalid",
            publisher_email="pub@aud.invalid",
            data_owner="admin@aud.invalid",
            timezone="UTC",
            erp_user="cal-sync@aud.invalid",
            erp_token="k:s",
            refresh_token="rt-aud",
            client_id="cid-aud",
            client_secret="csec-aud",
            enabled=True,
        )
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        pub_lkey = derive_logical_key(
            ownership_key,
            company_key="aud-co",
            site_fqdn="aud.erpnext.invalid",
            accounting_company="Audience Co",
            mapping_id="people_absences",
            calendar_id=people_cal_id,
            source_name="LAP-AUD-1",
            segment_role=SegmentRole.FULL,
        )
        pub_event_id = derive_provider_event_id(ownership_key, logical_key=pub_lkey, incarnation=0)

        # Seed a visibility=private event on People to prove emulator enforces Google reader masking ("Busy") while our default-visibility absence stays visible.
        gstate.calendars[people_cal_id].events["zzz-private-control"] = {
            "id": "zzz-private-control",
            "etag": '"p-etag-1"',
            "status": "confirmed",
            "summary": "Confidential HR One-on-One",
            "visibility": "private",
            "start": {"date": "2026-12-05"},
            "end": {"date": "2026-12-06"},
            "description": "Secret notes",
            "attendees": [],
            "reminders": {"useDefault": False, "overrides": []},
        }
        gstate.calendars[mgmt_cal_id].events["mgmt-restricted-1"] = {
            "id": "mgmt-restricted-1",
            "etag": '"m-etag-1"',
            "status": "confirmed",
            "summary": "Executive Board Offsite",
            "visibility": "default",
            "start": {"date": "2026-12-10"},
            "end": {"date": "2026-12-11"},
            "description": "",
            "attendees": [],
            "reminders": {"useDefault": False, "overrides": []},
        }

        headers = {"Authorization": "Bearer member-tok-1"}
        member_tok_file = tmp_path / "member.tok"
        readonly_tok_file = tmp_path / "member-ro.tok"
        atomic_write_private_file(member_tok_file, b"member-tok-1")
        atomic_write_private_file(readonly_tok_file, b"member-readonly-only")

        # 1. Before enrollment: denied read and subscribe (and subscribe without synthetic .invalid member email refuses loopback).
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{people_cal_id}/events", headers=headers, timeout=5
            ).status_code
            == 403
        )
        assert admin_cli.main(
            [
                "subscribe",
                "--calendar-id",
                people_cal_id,
                "--member-token-file",
                str(member_tok_file),
                "--api-base-url",
                f"{google_url}/calendar/v3",
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.CONFIG_ERROR)
        assert admin_cli.main(
            [
                "subscribe",
                "--calendar-id",
                people_cal_id,
                "--member-token-file",
                str(member_tok_file),
                "--member-email",
                "worker@aud.invalid",
                "--api-base-url",
                f"{google_url}/calendar/v3",
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.CONFIG_ERROR)

        # 2. Enroll in people-group: calendar.readonly refused subscribe; calendar.calendarlist succeeds.
        gstate.group_members.setdefault("people-group@aud.invalid", set()).add("worker@aud.invalid")
        assert admin_cli.main(
            [
                "subscribe",
                "--calendar-id",
                people_cal_id,
                "--member-token-file",
                str(readonly_tok_file),
                "--member-email",
                "worker@aud.invalid",
                "--api-base-url",
                f"{google_url}/calendar/v3",
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.CONFIG_ERROR)
        assert admin_cli.main(
            [
                "subscribe",
                "--calendar-id",
                people_cal_id,
                "--member-token-file",
                str(member_tok_file),
                "--member-email",
                "worker@aud.invalid",
                "--api-base-url",
                f"{google_url}/calendar/v3",
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)

        # 3. Verify distinct desktop (full resource + timeZone) and mobile (server-filtered partial fields) surfaces with visibility masking!
        cal_list_resp = requests.get(f"{google_url}/calendar/v3/users/me/calendarList", headers=headers, timeout=5)
        assert cal_list_resp.status_code == 200
        assert [(c["summary"], c["accessRole"]) for c in cal_list_resp.json()["items"]] == [("People", "reader")]

        desktop_body = requests.get(
            f"{google_url}/calendar/v3/calendars/{people_cal_id}/events",
            params={"singleEvents": "true", "timeZone": "UTC"},
            headers=headers,
            timeout=5,
        ).json()
        mobile_body = requests.get(
            f"{google_url}/calendar/v3/calendars/{people_cal_id}/events",
            params={
                "singleEvents": "true",
                "fields": "items(summary,start,end,visibility,description,attendees,reminders)",
            },
            headers=headers,
            timeout=5,
        ).json()

        # Normalize dynamic event ID/etag/extendedProperties on desktop view while keeping visibility & server-filtered mobile keys verbatim!
        desktop_normalized = [
            {
                "id": "<published-event-id>" if ev["id"] == pub_event_id else ev["id"],
                "summary": ev["summary"],
                "visibility": ev.get("visibility"),
                "start": ev["start"],
                "end": ev["end"],
                "description": ev.get("description"),
                "location": ev.get("location", ""),
                "attendees": ev.get("attendees"),
                "reminders": ev.get("reminders"),
                "transparency": ev.get("transparency"),
            }
            for ev in desktop_body["items"]
        ]
        assert {
            "desktop_timeZone": desktop_body.get("timeZone"),
            "desktop_items": desktop_normalized,
            "mobile_items": mobile_body["items"],
        } == snapshot
        assert "Confidential HR One-on-One" not in json.dumps(desktop_body)
        assert "Private surgery" not in json.dumps(desktop_body)

        # Reader is refused writes on People and cannot read Management.
        assert (
            requests.post(
                f"{google_url}/calendar/v3/calendars/{people_cal_id}/events",
                headers=headers,
                json={"summary": "Injected"},
                timeout=5,
            ).status_code
            == 403
        )
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{mgmt_cal_id}/events", headers=headers, timeout=5
            ).status_code
            == 403
        )

        # 4. Role change UP: add to mgmt-group and subscribe -> sees restricted Management event.
        gstate.group_members.setdefault("mgmt-group@aud.invalid", set()).add("worker@aud.invalid")
        assert admin_cli.main(
            [
                "subscribe",
                "--calendar-id",
                mgmt_cal_id,
                "--member-token-file",
                str(member_tok_file),
                "--member-email",
                "worker@aud.invalid",
                "--api-base-url",
                f"{google_url}/calendar/v3",
            ],
            env=SYNTHETIC_ADMIN_ENV,
        ) == int(ExitCode.OK)
        mgmt_resp = requests.get(f"{google_url}/calendar/v3/calendars/{mgmt_cal_id}/events", headers=headers, timeout=5)
        assert mgmt_resp.status_code == 200
        assert [ev["summary"] for ev in mgmt_resp.json()["items"]] == ["Executive Board Offsite"]

        # 5. Role change DOWN: remove from mgmt-group -> loses Management (403 & gone from calendarList), retains People (200).
        gstate.group_members["mgmt-group@aud.invalid"].discard("worker@aud.invalid")
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{mgmt_cal_id}/events", headers=headers, timeout=5
            ).status_code
            == 403
        )
        cal_list_after = requests.get(
            f"{google_url}/calendar/v3/users/me/calendarList", headers=headers, timeout=5
        ).json()["items"]
        assert [c["summary"] for c in cal_list_after] == ["People"]
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{people_cal_id}/events", headers=headers, timeout=5
            ).status_code
            == 200
        )

        # 6. Offboarding: remove from remaining group -> both calendars deny access immediately.
        gstate.group_members["people-group@aud.invalid"].discard("worker@aud.invalid")
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{people_cal_id}/events", headers=headers, timeout=5
            ).status_code
            == 403
        )
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{mgmt_cal_id}/events", headers=headers, timeout=5
            ).status_code
            == 403
        )


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP11")
def test_cold_recovery_after_state_loss_reconstructs_ownership_without_duplicates(tmp_path: Path) -> None:
    """Cold recovery with empty or corrupt local state reconstructs ownership from provider metadata with zero duplicates and untouched unrelated events."""
    fstate = FrappeEmulatorState(
        site_fqdn="cold.erpnext.invalid",
        users={"k:s": ("cal-sync@cold.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@cold.invalid": {
                "company": "Cold Recovery Co",
                "site_fqdn": "cold.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Cold Recovery Co", "first_name": "Nora"}],
        leave_applications=[
            {
                "name": "LAP-COLD-1",
                "employee": "EMP-1",
                "company": "Cold Recovery Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-09-10",
                "to_date": "2026-09-11",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-cold",
        client_id="cid-cold",
        client_secret="csec-cold",
        account_email="pub@cold.invalid",
        account_subject="sub-cold",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal = _seed_calendar(
        gstate,
        calendar_id="people-cold@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@cold.invalid",
        publisher_email="pub@cold.invalid",
        reader_group="team@cold.invalid",
    )
    cal.events["unrelated-board"] = {
        "id": "unrelated-board",
        "etag": '"u-etag-cold"',
        "status": "confirmed",
        "summary": "Quarterly Review",
        "start": {"date": "2026-09-20"},
        "end": {"date": "2026-09-21"},
    }

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, state_dir, result_file, _, _, _ = _setup_company_fixture(
            tmp_path,
            company_key="cold-co",
            site_fqdn="cold.erpnext.invalid",
            accounting_company="Cold Recovery Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@cold.invalid",
            publisher_email="pub@cold.invalid",
            data_owner="admin@cold.invalid",
            timezone="UTC",
            erp_user="cal-sync@cold.invalid",
            erp_token="k:s",
            refresh_token="rt-cold",
            client_id="cid-cold",
            client_secret="csec-cold",
            enabled=True,
        )
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert len(_active_events(cal)) == 2

        # Wipe and corrupt local state directory -> cold run reconstructs ownership with zero duplicates.
        (state_dir / STATE_FILENAME).write_text("{corrupt-diagnostic", encoding="utf-8")
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert len(_active_events(cal)) == 2
        result = json.loads(result_file.read_text(encoding="utf-8"))
        assert result["metrics"] == {"created": 0, "updated": 0, "deleted": 0, "unchanged": 1, "errors": 0}
        assert cal.events["unrelated-board"]["summary"] == "Quarterly Review"


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP12")
def test_standalone_encrypted_grant_rotation_reencrypts_in_place_for_next_run(
    tmp_path: Path,
) -> None:
    """Standalone rotation re-encrypts in place without plaintext leakage so subsequent runs authenticate cleanly with the rotated grant."""
    fstate = FrappeEmulatorState(
        site_fqdn="rot.erpnext.invalid",
        users={"k:s": ("cal-sync@rot.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@rot.invalid": {
                "company": "Rotation Co",
                "site_fqdn": "rot.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Rotation Co", "first_name": "Pia"}],
        leave_applications=[
            {
                "name": "LAP-ROT-1",
                "employee": "EMP-1",
                "company": "Rotation Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-10-10",
                "to_date": "2026-10-10",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-standalone-1",
        client_id="cid-rot",
        client_secret="csec-rot",
        account_email="pub@rot.invalid",
        account_subject="sub-rot",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    gstate.rotate_refresh_on_next["rt-standalone-1"] = "rt-standalone-2"
    cal = _seed_calendar(
        gstate,
        calendar_id="people-rot@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@rot.invalid",
        publisher_email="pub@rot.invalid",
        reader_group="team@rot.invalid",
    )

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env_sa, _, _, _, updates_sa, key_sa, _ = _setup_company_fixture(
            tmp_path / "standalone",
            company_key="rot-co",
            site_fqdn="rot.erpnext.invalid",
            accounting_company="Rotation Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@rot.invalid",
            publisher_email="pub@rot.invalid",
            data_owner="admin@rot.invalid",
            timezone="UTC",
            erp_user="cal-sync@rot.invalid",
            erp_token="k:s",
            refresh_token="rt-standalone-1",
            client_id="cid-rot",
            client_secret="csec-rot",
            enabled=True,
            encrypt_grant=True,
            host_lock_held=False,
        )
        assert cli.main([CommandName.RUN.value], env=env_sa) == int(ExitCode.OK)
        assert not (updates_sa / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT).exists()
        grant_path_sa = Path(env_sa["INSTRUKT_APP_CREDENTIALS_DIR"]) / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
        raw_envelope = json.loads(grant_path_sa.read_text(encoding="utf-8"))
        assert raw_envelope.get("encrypted_envelope") is True
        assert "rt-standalone-2" not in json.dumps(raw_envelope)
        dec = decrypt_grant_envelope(
            raw_envelope,
            key=bytes.fromhex(key_sa.read_text(encoding="utf-8").strip()),
            expected_context=EnvelopeContext(
                company_key="rot-co",
                app_id=PACKAGE_NAME,
                account_id="pub@rot.invalid",
                client_id="cid-rot",
            ),
        )
        assert dec["refresh_token"] == "rt-standalone-2"
        # Subsequent standalone invocation succeeds cleanly using the rotated encrypted grant!
        assert cli.main([CommandName.CHECK.value], env=env_sa) == int(ExitCode.OK)


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP13")
def test_concurrent_invocation_stops_cleanly_when_default_exclusive_lock_is_held(tmp_path: Path) -> None:
    """Overlapping standalone invocation stops before any ERP, OAuth, credential, state, or calendar work."""
    fstate = FrappeEmulatorState(
        site_fqdn="lock.erpnext.invalid",
        users={"k:s": ("cal-sync@lock.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@lock.invalid": {
                "company": "Lock Co",
                "site_fqdn": "lock.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Lock Co", "first_name": "Luka"}],
        leave_applications=[
            {
                "name": "LAP-LOCK-1",
                "employee": "EMP-1",
                "company": "Lock Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-10-15",
                "to_date": "2026-10-16",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-lock",
        client_id="cid-lock",
        client_secret="csec-lock",
        account_email="pub@lock.invalid",
        account_subject="sub-lock",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    gstate.rotate_refresh_on_next["rt-lock"] = "rt-lock-rotated"
    cal = _seed_calendar(
        gstate,
        calendar_id="people-lock@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@lock.invalid",
        publisher_email="pub@lock.invalid",
        reader_group="team@lock.invalid",
    )

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, state_dir, result_file, updates_dir, _, _ = _setup_company_fixture(
            tmp_path,
            company_key="lock-co",
            site_fqdn="lock.erpnext.invalid",
            accounting_company="Lock Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@lock.invalid",
            publisher_email="pub@lock.invalid",
            data_owner="admin@lock.invalid",
            timezone="UTC",
            erp_user="cal-sync@lock.invalid",
            erp_token="k:s",
            refresh_token="rt-lock",
            client_id="cid-lock",
            client_secret="csec-lock",
            enabled=True,
            explicit_lock_file=False,
        )
        state_file = state_dir / STATE_FILENAME
        state_file.write_text('{"schema_version": 1, "unresolved_cleanup": []}\n', encoding="utf-8")
        state_bytes_before = state_file.read_bytes()
        grant_file = Path(env["INSTRUKT_APP_CREDENTIALS_DIR"]) / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
        grant_bytes_before = grant_file.read_bytes()

        default_lock = resolve_effective_lock_path(
            None,
            state_dir=state_dir,
            company_key="lock-co",
            app_id=PACKAGE_NAME,
            host_lock_held=False,
        )
        assert default_lock is not None
        assert default_lock.parent != state_dir
        fd = os.open(str(default_lock), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
            result = json.loads(result_file.read_text(encoding="utf-8"))
            assert result["failure_class"] == FailureClass.TRANSIENT.value
            assert result["retryable"] is True
            assert fstate.page_calls == 0
            assert gstate.oauth_calls == 0
            assert _active_events(cal) == []
            assert state_file.read_bytes() == state_bytes_before
            assert grant_file.read_bytes() == grant_bytes_before
            assert not (updates_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT).exists()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP14")
def test_external_drift_with_injected_forbidden_fields_repairs_across_conditional_conflict(
    tmp_path: Path,
) -> None:
    """Drifted managed event with injected links, attachments, and conferencing data repairs cleanly across HTTP 412 conflict while preserving unrelated events."""
    fstate = FrappeEmulatorState(
        site_fqdn="drift.erpnext.invalid",
        users={"k:s": ("cal-sync@drift.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@drift.invalid": {
                "company": "Drift Co",
                "site_fqdn": "drift.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Drift Co", "first_name": "Tara"}],
        leave_applications=[
            {
                "name": "LAP-DRIFT-1",
                "employee": "EMP-1",
                "company": "Drift Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-09-01",
                "to_date": "2026-09-02",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-drift",
        client_id="cid-drift",
        client_secret="csec-drift",
        account_email="pub@drift.invalid",
        account_subject="sub-drift",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal = _seed_calendar(
        gstate,
        calendar_id="people-drift@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@drift.invalid",
        publisher_email="pub@drift.invalid",
        reader_group="team@drift.invalid",
    )
    cal.events["unrelated-meeting"] = {
        "id": "unrelated-meeting",
        "etag": '"u-etag-drift"',
        "status": "confirmed",
        "summary": "Board Review",
        "start": {"date": "2026-09-05"},
        "end": {"date": "2026-09-06"},
    }

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, _, _, _, _, ownership_key = _setup_company_fixture(
            tmp_path,
            company_key="drift-co",
            site_fqdn="drift.erpnext.invalid",
            accounting_company="Drift Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@drift.invalid",
            publisher_email="pub@drift.invalid",
            data_owner="admin@drift.invalid",
            timezone="UTC",
            erp_user="cal-sync@drift.invalid",
            erp_token="k:s",
            refresh_token="rt-drift",
            client_id="cid-drift",
            client_secret="csec-drift",
            enabled=True,
        )
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        lkey = derive_logical_key(
            ownership_key,
            company_key="drift-co",
            site_fqdn="drift.erpnext.invalid",
            accounting_company="Drift Co",
            mapping_id="people_absences",
            calendar_id=cal.calendar_id,
            source_name="LAP-DRIFT-1",
            segment_role=SegmentRole.FULL,
        )
        first_id = derive_provider_event_id(ownership_key, logical_key=lkey, incarnation=0)
        cal.events[first_id]["location"] = "Private Clinic"
        cal.events[first_id]["source"] = {"url": "https://private.invalid/secret"}
        cal.events[first_id]["attachments"] = [{"fileUrl": "https://private.invalid/doc.pdf"}]
        cal.events[first_id]["conferenceData"] = {"conferenceId": "meet-secret-123"}
        gstate.bump_etag_before_put.add(first_id)

        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert gstate.conflict_412_count == 1
        repaired = cal.events[first_id]
        assert repaired["summary"] == "Tara away"
        assert repaired.get("location", "") == ""
        assert "source" not in repaired
        assert repaired.get("attachments", []) == []
        assert "conferenceData" not in repaired
        assert cal.events["unrelated-meeting"]["summary"] == "Board Review"


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP15")
def test_reappearing_absence_advances_deterministically_past_deleted_tombstone(
    tmp_path: Path,
) -> None:
    """Re-approving an absence whose prior event left a provider deleted tombstone publishes cleanly at the next incarnation."""
    fstate = FrappeEmulatorState(
        site_fqdn="tomb.erpnext.invalid",
        users={"k:s": ("cal-sync@tomb.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@tomb.invalid": {
                "company": "Tombstone Co",
                "site_fqdn": "tomb.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Tombstone Co", "first_name": "Tara"}],
        leave_applications=[
            {
                "name": "LAP-TOMB-1",
                "employee": "EMP-1",
                "company": "Tombstone Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-09-01",
                "to_date": "2026-09-02",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-tomb",
        client_id="cid-tomb",
        client_secret="csec-tomb",
        account_email="pub@tomb.invalid",
        account_subject="sub-tomb",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    cal = _seed_calendar(
        gstate,
        calendar_id="people-tomb@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@tomb.invalid",
        publisher_email="pub@tomb.invalid",
        reader_group="team@tomb.invalid",
    )
    cal.events["unrelated-meeting"] = {
        "id": "unrelated-meeting",
        "etag": '"u-etag-tomb"',
        "status": "confirmed",
        "summary": "Board Review",
        "start": {"date": "2026-09-05"},
        "end": {"date": "2026-09-06"},
    }

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, _, _, _, _, ownership_key = _setup_company_fixture(
            tmp_path,
            company_key="tomb-co",
            site_fqdn="tomb.erpnext.invalid",
            accounting_company="Tombstone Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@tomb.invalid",
            publisher_email="pub@tomb.invalid",
            data_owner="admin@tomb.invalid",
            timezone="UTC",
            erp_user="cal-sync@tomb.invalid",
            erp_token="k:s",
            refresh_token="rt-tomb",
            client_id="cid-tomb",
            client_secret="csec-tomb",
            enabled=True,
        )
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        lkey = derive_logical_key(
            ownership_key,
            company_key="tomb-co",
            site_fqdn="tomb.erpnext.invalid",
            accounting_company="Tombstone Co",
            mapping_id="people_absences",
            calendar_id=cal.calendar_id,
            source_name="LAP-TOMB-1",
            segment_role=SegmentRole.FULL,
        )
        first_id = derive_provider_event_id(ownership_key, logical_key=lkey, incarnation=0)
        fstate.leave_applications[0]["docstatus"] = 2
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert cal.events[first_id]["status"] == "cancelled"
        assert len(_active_events(cal)) == 1

        fstate.leave_applications[0]["docstatus"] = 1
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        second_id = derive_provider_event_id(ownership_key, logical_key=lkey, incarnation=1)
        assert second_id in cal.events
        assert cal.events[second_id]["status"] == "confirmed"
        assert len(_active_events(cal)) == 2
        assert cal.events["unrelated-meeting"]["summary"] == "Board Review"


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP16")
def test_revoked_runtime_oauth_grant_fails_closed_with_auth_error(
    tmp_path: Path,
) -> None:
    """Revoked runtime Google OAuth grant stops reconciliation with non-retryable AUTH_ERROR (30) and zero mutations."""
    fstate = FrappeEmulatorState(
        site_fqdn="rev.erpnext.invalid",
        users={"k:s": ("cal-sync@rev.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@rev.invalid": {
                "company": "Revoke Co",
                "site_fqdn": "rev.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
        employees=[{"name": "EMP-1", "company": "Revoke Co", "first_name": "Pia"}],
        leave_applications=[
            {
                "name": "LAP-REV-1",
                "employee": "EMP-1",
                "company": "Revoke Co",
                "docstatus": 1,
                "status": "Approved",
                "from_date": "2026-10-10",
                "to_date": "2026-10-10",
                "half_day": 0,
                "half_day_date": None,
            }
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-revoked",
        client_id="cid-rev",
        client_secret="csec-rev",
        account_email="pub@rev.invalid",
        account_subject="sub-rev",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    gstate.refresh_tokens["rt-revoked"]["revoked"] = True
    cal = _seed_calendar(
        gstate,
        calendar_id="people-rev@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@rev.invalid",
        publisher_email="pub@rev.invalid",
        reader_group="team@rev.invalid",
    )

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, _, result_file, _, _, _ = _setup_company_fixture(
            tmp_path,
            company_key="rev-co",
            site_fqdn="rev.erpnext.invalid",
            accounting_company="Revoke Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@rev.invalid",
            publisher_email="pub@rev.invalid",
            data_owner="admin@rev.invalid",
            timezone="UTC",
            erp_user="cal-sync@rev.invalid",
            erp_token="k:s",
            refresh_token="rt-revoked",
            client_id="cid-rev",
            client_secret="csec-rev",
            enabled=True,
        )
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.AUTH_ERROR)
        result = json.loads(result_file.read_text(encoding="utf-8"))
        assert result["failure_class"] == FailureClass.AUTH_ERROR.value
        assert result["retryable"] is False
        assert _active_events(cal) == []
        assert fstate.write_attempts == 0


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP17")
def test_hosted_tmpfs_rotation_writes_renewable_grant_to_protected_updates_dir(
    tmp_path: Path,
) -> None:
    """Hosted guest supervision (INSTRUKT_APP_LOCK_HELD=1) writes rotated renewable OAuth grant to credential_updates_dir without leaking into state or result."""
    fstate = FrappeEmulatorState(
        site_fqdn="host.erpnext.invalid",
        users={"k:s": ("cal-sync@host.invalid", {ERP_ROLE})},
        bindings={
            "cal-sync@host.invalid": {
                "company": "Hosted Co",
                "site_fqdn": "host.erpnext.invalid",
                "display_name_field": "first_name",
            }
        },
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-hosted-1",
        client_id="cid-hosted",
        client_secret="csec-hosted",
        account_email="pub@host.invalid",
        account_subject="sub-host",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    gstate.rotate_refresh_on_next["rt-hosted-1"] = "rt-hosted-2"
    cal = _seed_calendar(
        gstate,
        calendar_id="people-host@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@host.invalid",
        publisher_email="pub@host.invalid",
        reader_group="team@host.invalid",
    )

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env_host, _, state_dir, result_file, updates_host, _, _ = _setup_company_fixture(
            tmp_path / "hosted",
            company_key="host-co",
            site_fqdn="host.erpnext.invalid",
            accounting_company="Hosted Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal.calendar_id,
            audience="people",
            reader_group="team@host.invalid",
            publisher_email="pub@host.invalid",
            data_owner="admin@host.invalid",
            timezone="UTC",
            erp_user="cal-sync@host.invalid",
            erp_token="k:s",
            refresh_token="rt-hosted-1",
            client_id="cid-hosted",
            client_secret="csec-hosted",
            enabled=True,
            encrypt_grant=False,
            host_lock_held=True,
        )
        assert cli.main([CommandName.CHECK.value], env=env_host) == int(ExitCode.OK)
        hosted_update = updates_host / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
        assert hosted_update.exists()
        assert json.loads(hosted_update.read_text(encoding="utf-8"))["refresh_token"] == "rt-hosted-2"
        assert "rt-hosted-2" not in result_file.read_text(encoding="utf-8")
        assert not (state_dir / STATE_FILENAME).exists()
