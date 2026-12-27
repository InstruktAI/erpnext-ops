"""Scenario-bound functional acceptance tests for calendar_publisher (UC-CP1 through UC-CP10)."""

import fcntl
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
    CalendarOwnershipMode,
    CommandName,
    ExitCode,
    FailureClass,
    ResultStatus,
    SegmentRole,
)
from calendar_publisher.packaging import build_wheelhouse_release, verify_release_bundle
from calendar_publisher.projection import derive_logical_key, derive_provider_event_id
from calendar_publisher.state_and_alerts import STATE_FILENAME, CollectingAlertSink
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
    full_day_template: str = "{display_name} away",
    partial_day_template: str = "{display_name} away (half day)",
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
                "full_day_template": full_day_template,
                "partial_day_template": partial_day_template,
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
    """Validation passes only when bindings, read-only source denial, ownership, scopes, ACLs, custody, and templates hold."""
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

        # Disabled-by-default run performs zero provider writes and zero ERP writes.
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert _active_events(cal) == []

        # Valid pre-activation check passes with ZERO ERP write probes (read-only preflight).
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

        # Display-name field policy mismatch fails closed.
        mismatch_cfg = json.loads(config_file.read_text(encoding="utf-8"))
        mismatch_cfg["expected_display_name_field"] = "preferred_name"
        _write_json(config_file, mismatch_cfg)
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert (
            json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.PERMISSION_ERROR.value
        )
        mismatch_cfg["expected_display_name_field"] = "first_name"
        _write_json(config_file, mismatch_cfg)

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

        # Forbidden template placeholder, bare display_name without away label, and identical templates all fail closed.
        for full_t, partial_t in (
            ("{display_name} ({reason})", "{display_name} away (half day)"),
            ("{display_name}", "{display_name} away (half day)"),
            ("{display_name} away", "{display_name} away"),
        ):
            bad_cfg = json.loads(config_file.read_text(encoding="utf-8"))
            bad_cfg["mappings"][0]["full_day_template"] = full_t
            bad_cfg["mappings"][0]["partial_day_template"] = partial_t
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
            # Will be unchanged after initial publish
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
            # Will be rescheduled -> planned update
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
            # Will be cancelled -> planned delete (with drifted external summary that MUST NOT echo in preview)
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
        # Seed baseline managed events cleanly via initial run.
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        _ = capsys.readouterr()

        # Mutate ERP source so preview sees all 4 diff categories: create (3 half-day split segments), update (1), delete (1), unchanged (1), plus unrelated (1).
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
        # Inject uncontrolled text into the soon-to-be-deleted event summary to prove deletion preview never echoes it.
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

        # Disable mapping before preview to prove preview runs safely while disabled.
        disabled_cfg = json.loads(config_file.read_text(encoding="utf-8"))
        disabled_cfg["mappings"][0]["enabled"] = False
        _write_json(config_file, disabled_cfg)

        events_before = json.dumps(cal.events, sort_keys=True)
        exit_code = cli.main([CommandName.PREVIEW.value], env=env)
        captured = capsys.readouterr()

    assert exit_code == int(ExitCode.OK)
    normalized_preview = captured.out.replace(del_event_id, "<deleted-event-id>").rstrip("\n")
    assert normalized_preview == snapshot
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
        # Initial multi-page backfill (page_size=1 across 3 leaves + paginated ACL + empty intermediate provider page).
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert len(_active_events(cal)) == 3

        # Reschedule LAP-001, amend LAP-002 -> LAP-002-1 (cancel LAP-002), lose approval on LAP-003.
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

        # Incomplete/truncated source scan must NEVER delete existing events.
        fstate.truncate_first_page = True
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.TRANSIENT.value
        assert len(_active_events(cal)) == 2
        fstate.truncate_first_page = False

        # Missing terminal provider nextSyncToken refuses mutation/deletion.
        gstate.omit_next_sync_token = True
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
        assert len(_active_events(cal)) == 2
        gstate.omit_next_sync_token = False

        # Mid-scan mutation invalidates generation and refuses deletions.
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
def test_idempotent_recovery_from_ambiguous_writes_tombstones_drift_conflicts_and_cold_state_loss(
    tmp_path: Path,
) -> None:
    """Recovery across ambiguous inserts, extra-field drift with real HTTP 412 conflict, tombstones, and cold restart preserves unrelated events."""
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
        env, _, state_dir, _, _, _, ownership_key = _setup_company_fixture(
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
        # 1. Ambiguous insert timeout AFTER provider committed write -> zero duplicates on recovery.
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

        # 2. External drift (injected location + source link + altered summary) + REAL HTTP 412 mid-update conflict -> re-read and repaired cleanly.
        cal.events[first_id]["summary"] = "Manually Altered"
        cal.events[first_id]["location"] = "Private Clinic"
        cal.events[first_id]["source"] = {"url": "https://private.invalid/secret"}
        gstate.bump_etag_before_put.add(first_id)
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert gstate.conflict_412_count == 1
        assert cal.events[first_id]["summary"] == "Tara away"
        assert cal.events[first_id].get("location", "") == ""
        assert "source" not in cal.events[first_id]

        # 3. Cancel -> leaves deleted tombstone at first_id; re-approve -> deterministic successor incarnation.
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

        # 4. Cold recovery even with empty/corrupt local diagnostic file -> reconstructs ownership with zero duplicates.
        (state_dir / STATE_FILENAME).write_text("{not-json-diagnostic", encoding="utf-8")
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert len(_active_events(cal)) == 2
        assert cal.events["unrelated-meeting"]["summary"] == "Board Review"


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP6")
def test_outage_isolation_grant_rotation_revocation_lock_contention_and_redacted_alerts(tmp_path: Path) -> None:
    """Failing first mapping isolates healthy second mapping, quota 403 retries, rotated grants persist, default standalone lock contends, and alerts stay redacted."""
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
    gstate.rotate_refresh_on_next["rt-iso-1"] = "rt-iso-2"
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
    # Healthy second calendar also sees a transient Google 403 quota error once -> retried cleanly.
    gstate.quota_403_once.add(cal_ok.calendar_id)

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        # Place failing mapping FIRST and healthy mapping SECOND to prove isolation does not abort remaining mappings.
        env, _, state_dir, result_file, updates_dir, _, _ = _setup_company_fixture(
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
            explicit_lock_file=False,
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
        alerts_sink = CollectingAlertSink()
        # 1. First mapping fails transiently -> second mapping STILL succeeds, rotated grant persists, alert is structured and redacted.
        exit_code = cli.main([CommandName.RUN.value], env=env, alert_sink=alerts_sink)
        assert exit_code == int(ExitCode.TRANSIENT)
        assert len(_active_events(cal_ok)) == 1
        assert fstate.write_attempts == 0
        result_data = json.loads(result_file.read_text(encoding="utf-8"))
        assert result_data["status"] == ResultStatus.PARTIAL.value
        assert result_data["metrics"]["created"] == 1
        assert result_data["metrics"]["errors"] == 1

        rotated_file = updates_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
        assert rotated_file.exists()
        assert json.loads(rotated_file.read_text(encoding="utf-8"))["refresh_token"] == "rt-iso-2"

        # Positively assert emitted redacted alert content AND absence of secrets/names.
        assert len(alerts_sink.alerts) == 1
        emitted = alerts_sink.alerts[0]
        assert emitted.episode_key == "calendar-publisher:iso-co:ops_absences:transient"
        assert emitted.failure_class is FailureClass.TRANSIENT
        assert emitted.mapping_id == "ops_absences"
        assert emitted.retryable is True
        assert emitted.recovery_action == "retry-on-next-bounded-run"
        alert_blob = json.dumps([a.to_dict() for a in alerts_sink.alerts])
        for forbidden in ("SecretNameVal", "rt-iso-1", "rt-iso-2", "csec-iso", "k:s"):
            assert forbidden not in alert_blob
            assert forbidden not in result_file.read_text(encoding="utf-8")

        # 2. Default standalone exclusive lock (NO --lock-file flag!) blocks concurrent invocation.
        default_lock = resolve_effective_lock_path(
            None,
            state_dir=state_dir,
            company_key="iso-co",
            app_id=PACKAGE_NAME,
            host_lock_held=False,
        )
        assert default_lock is not None
        assert default_lock.parent != state_dir
        fd = os.open(str(default_lock), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # 3. Revoked authorization stops cleanly with AUTH_ERROR (exit 30) and emits auth_error alert.
        gstate.outage_calendars.clear()
        gstate.refresh_tokens["rt-iso-1"]["revoked"] = True
        revoked_sink = CollectingAlertSink()
        assert cli.main([CommandName.RUN.value], env=env, alert_sink=revoked_sink) == int(ExitCode.AUTH_ERROR)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.AUTH_ERROR.value
        assert len(revoked_sink.alerts) == 2
        assert {a.mapping_id for a in revoked_sink.alerts} == {"ops_absences", "people_absences"}
        assert all(a.failure_class is FailureClass.AUTH_ERROR for a in revoked_sink.alerts)


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP7")
def test_administrative_provisioning_separate_oauth_rotation_and_key_reencryption(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Administrative CLI drives discovery, adoption/creation, managed ACL sync/revoke, PKCE exchange, key rotation, and revocation separately from MCP."""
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
            # Pre-existing matching reader group must be preserved on adoption and NOT revoked later.
            "group:legacy-team@adm.invalid": {
                "id": "group:legacy-team@adm.invalid",
                "role": "reader",
                "scope": {"type": "group", "value": "legacy-team@adm.invalid"},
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

        # 1. Discover existing calendar via admin CLI.
        assert admin_cli.main(["discover", *common_admin_args]) == int(ExitCode.OK)
        discovered = json.loads(capsys.readouterr().out)
        assert [c["calendar_id"] for c in discovered] == [existing_cal.calendar_id]

        # 2. Adopt existing calendar via admin CLI.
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
            ]
        ) == int(ExitCode.OK)
        adopted_out = json.loads(capsys.readouterr().out)
        assert adopted_out["calendar_id"] == existing_cal.calendar_id

        # 3. Sync ACLs on adopted calendar: pre-existing grant is preserved and NOT recorded as managed; only new grants are managed.
        inventory_file = tmp_path / "managed-acls.json"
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
            ]
        ) == int(ExitCode.OK)
        sync_out = json.loads(capsys.readouterr().out)
        managed_ids = {g["rule_id"] for g in sync_out["managed_grants"]}
        assert managed_ids == {"group:extra-group@adm.invalid", "user:pub@adm.invalid"}

        # Externally mutate one managed grant role -> revoke-acl MUST skip it while revoking unchanged managed grants and preserving pre-existing grant.
        existing_cal.acls["group:extra-group@adm.invalid"]["role"] = "writer"
        assert admin_cli.main(
            [
                "revoke-acl",
                *common_admin_args,
                "--calendar-id",
                existing_cal.calendar_id,
                "--inventory-file",
                str(inventory_file),
            ]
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
            ]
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
            ]
        ) == int(ExitCode.OK)
        _ = capsys.readouterr()

        # 5. Interactive PKCE S256 offline OAuth enrollment via admin CLI with file-based secrets and parsed URL assertions.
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
            ]
        ) == int(ExitCode.OK)
        auth_stdout = capsys.readouterr().out
        auth_out = json.loads(auth_stdout)
        pkce_state = json.loads(pkce_state_file.read_text(encoding="utf-8"))
        # Verifier MUST NOT be printed to stdout.
        assert pkce_state["code_verifier"] not in auth_stdout
        parsed_auth = urlsplit(auth_out["authorization_url"])
        auth_qs = parse_qs(parsed_auth.query)
        assert auth_qs["access_type"] == ["offline"]
        assert auth_qs["code_challenge_method"] == ["S256"]
        assert auth_qs["state"] == [pkce_state["state"]]
        requested_scopes = set(auth_qs["scope"][0].split())
        assert set(DEFAULT_ADOPTED_SCOPES).issubset(requested_scopes)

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
            ]
        ) == int(ExitCode.AUTH_ERROR)
        _ = capsys.readouterr()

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
            ]
        ) == int(ExitCode.OK)
        exchanged = json.loads(capsys.readouterr().out)
        assert exchanged["encrypted"] is True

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

            # HTTP 400 on revoke fails cleanly rather than reporting success.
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
                ]
            ) == int(ExitCode.AUTH_ERROR)
            gstate.revocation_400_tokens.remove(issued_refresh)

            # Confirmed HTTP 200 revocation invalidates publisher grant while preserving independent MCP project grant.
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
                ]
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

        # Dry-run cleanup deletes nothing.
        assert cli.main([CommandName.CLEANUP.value, "--dry-run"], env=env) == int(ExitCode.OK)
        assert len(_active_events(adopted_cal)) == 2

        # Active cleanup deletes ONLY managed entries, preserves unrelated entry and adopted calendar.
        assert cli.main([CommandName.CLEANUP.value], env=env) == int(ExitCode.OK)
        assert adopted_cal.calendar_id in gstate.calendars
        assert [ev["id"] for ev in _active_events(adopted_cal)] == ["manual-holiday"]
        assert json.loads((state_dir / STATE_FILENAME).read_text(encoding="utf-8"))["unresolved_cleanup"] == []

        # Re-publish, simulate transient outage during cleanup -> exits TRANSIENT (not AUTH_ERROR) and records unresolved_cleanup.
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        gstate.outage_calendars.add(adopted_cal.calendar_id)
        assert cli.main([CommandName.CLEANUP.value], env=env) == int(ExitCode.TRANSIENT)
        assert json.loads((state_dir / STATE_FILENAME).read_text(encoding="utf-8"))["unresolved_cleanup"] == [
            "people_absences"
        ]
        gstate.outage_calendars.clear()

        # Revoke access -> cleanup exits AUTH_ERROR and preserves unresolved_cleanup backlog.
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
def test_unchanged_verified_release_operates_across_two_isolated_synthetic_companies(tmp_path: Path) -> None:
    """One SHA-256-verified real wheelhouse release installs offline into two isolated venvs and runs check, preview, and run without checkout imports."""
    archive_path = tmp_path / "dist" / f"{PACKAGE_NAME}-{PACKAGE_VERSION}.tar.gz"
    built = build_wheelhouse_release(
        package_source_dir=REPO_ROOT / "apps" / "calendar_publisher",
        output_archive=archive_path,
        include_installed_dependencies=True,
    )
    verified = verify_release_bundle(archive_path, expected_sha256=built.sha256)
    assert verified.package == PACKAGE_NAME
    assert verified.version == PACKAGE_VERSION

    # Install the exact same verified archive into TWO completely separate clean virtual environments.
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
        # Scrubbed environment with ZERO PYTHONPATH and cwd outside the repository checkout.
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
            full_day_template="{display_name} out of office",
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
            partial_day_template="{display_name} partial day off",
        )

        # Prove check, preview (non-mutating), and run through BOTH isolated installed release binaries.
        assert _run_isolated(alpha_bin, CommandName.CHECK.value, env_a, alpha_dir).returncode == int(ExitCode.OK)
        assert _run_isolated(beta_bin, CommandName.CHECK.value, env_b, beta_dir).returncode == int(ExitCode.OK)

        prev_a = _run_isolated(alpha_bin, CommandName.PREVIEW.value, env_a, alpha_dir)
        prev_b = _run_isolated(beta_bin, CommandName.PREVIEW.value, env_b, beta_dir)
        assert prev_a.returncode == int(ExitCode.OK) and "Ines out of office" in prev_a.stdout
        assert prev_b.returncode == int(ExitCode.OK) and "Devon partial day off" in prev_b.stdout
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
    """Admin-provisioned audiences enforce subscription scopes, reader-only sanitized desktop/mobile payloads, gaining and losing role access, and offboarding."""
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
    # Member with only calendar.readonly cannot subscribe CalendarList; member with calendar.calendarlist + events.readonly can.
    gstate.issue_member_token(
        token="member-readonly-only",
        email="worker@aud.invalid",
        scopes=("https://www.googleapis.com/auth/calendar.readonly",),
    )
    gstate.issue_member_token(token="member-tok-1", email="worker@aud.invalid")

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        # Provision BOTH People and Management calendars through the actual administrative CLI.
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
        assert admin_cli.main(["create", *admin_args, "--summary", "People", "--timezone", "UTC"]) == int(ExitCode.OK)
        people_cal_id = json.loads(capsys.readouterr().out)["calendar_id"]
        assert admin_cli.main(["create", *admin_args, "--summary", "Management", "--timezone", "UTC"]) == int(
            ExitCode.OK
        )
        mgmt_cal_id = json.loads(capsys.readouterr().out)["calendar_id"]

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
            ]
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
            ]
        ) == int(ExitCode.OK)
        _ = capsys.readouterr()

        # Publish approved absence to People and seed a restricted event on Management.
        env, _, _, _, _, _, _ = _setup_company_fixture(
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
        gstate.calendars[mgmt_cal_id].events["mgmt-restricted-1"] = {
            "id": "mgmt-restricted-1",
            "etag": '"m-etag-1"',
            "status": "confirmed",
            "summary": "Executive Board Offsite",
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

        # 1. Before enrollment: member cannot read or subscribe to People or Management.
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
            ]
        ) == int(ExitCode.CONFIG_ERROR)

        # 2. Enroll in people-group: insufficient calendar.readonly scope cannot subscribe; proper calendar.calendarlist subscribes.
        gstate.group_members.setdefault("people-group@aud.invalid", set()).add("worker@aud.invalid")
        assert admin_cli.main(
            [
                "subscribe",
                "--calendar-id",
                people_cal_id,
                "--member-token-file",
                str(readonly_tok_file),
                "--api-base-url",
                f"{google_url}/calendar/v3",
            ]
        ) == int(ExitCode.CONFIG_ERROR)
        assert admin_cli.main(
            [
                "subscribe",
                "--calendar-id",
                people_cal_id,
                "--member-token-file",
                str(member_tok_file),
                "--api-base-url",
                f"{google_url}/calendar/v3",
            ]
        ) == int(ExitCode.OK)

        # 3. Verify subscribed CalendarList and desktop/mobile sanitized all-day reader payloads (via snapshot).
        cal_list_resp = requests.get(f"{google_url}/calendar/v3/users/me/calendarList", headers=headers, timeout=5)
        assert cal_list_resp.status_code == 200
        subscribed_cals = [(c["summary"], c["accessRole"]) for c in cal_list_resp.json()["items"]]
        assert subscribed_cals == [("People", "reader")]

        desktop_resp = requests.get(
            f"{google_url}/calendar/v3/calendars/{people_cal_id}/events",
            params={"singleEvents": "true", "timeZone": "UTC"},
            headers=headers,
            timeout=5,
        )
        mobile_resp = requests.get(
            f"{google_url}/calendar/v3/calendars/{people_cal_id}/events",
            params={"singleEvents": "true", "fields": "items(summary,start,end,description,attendees,reminders)"},
            headers=headers,
            timeout=5,
        )
        assert desktop_resp.status_code == 200 and mobile_resp.status_code == 200
        reader_surface = {
            "desktop": [
                {
                    "summary": ev["summary"],
                    "start": ev["start"],
                    "end": ev["end"],
                    "description": ev["description"],
                    "attendees": ev["attendees"],
                    "reminders": ev["reminders"],
                }
                for ev in desktop_resp.json()["items"]
            ],
            "mobile": [
                {
                    "summary": ev["summary"],
                    "start": ev["start"],
                    "end": ev["end"],
                    "description": ev["description"],
                    "attendees": ev["attendees"],
                    "reminders": ev["reminders"],
                }
                for ev in mobile_resp.json()["items"]
            ],
        }
        assert reader_surface == snapshot
        assert "Private surgery" not in json.dumps(desktop_resp.json())
        assert "Medical Leave" not in json.dumps(desktop_resp.json())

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

        # 4. Role change UP: add to mgmt-group and subscribe -> gains visibility of restricted Management event.
        gstate.group_members.setdefault("mgmt-group@aud.invalid", set()).add("worker@aud.invalid")
        assert admin_cli.main(
            [
                "subscribe",
                "--calendar-id",
                mgmt_cal_id,
                "--member-token-file",
                str(member_tok_file),
                "--api-base-url",
                f"{google_url}/calendar/v3",
            ]
        ) == int(ExitCode.OK)
        mgmt_resp = requests.get(f"{google_url}/calendar/v3/calendars/{mgmt_cal_id}/events", headers=headers, timeout=5)
        assert mgmt_resp.status_code == 200
        assert [ev["summary"] for ev in mgmt_resp.json()["items"]] == ["Executive Board Offsite"]

        # 5. Role change DOWN: remove from mgmt-group while remaining in people-group -> loses Management access AND retains People.
        gstate.group_members["mgmt-group@aud.invalid"].discard("worker@aud.invalid")
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{mgmt_cal_id}/events", headers=headers, timeout=5
            ).status_code
            == 403
        )
        cal_list_after_demotion = requests.get(
            f"{google_url}/calendar/v3/users/me/calendarList", headers=headers, timeout=5
        ).json()["items"]
        assert [c["summary"] for c in cal_list_after_demotion] == ["People"]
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
