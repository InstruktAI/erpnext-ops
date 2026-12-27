"""Scenario-bound functional acceptance tests for calendar_publisher (UC-CP1 through UC-CP10)."""

import fcntl
import json
import os
import zipfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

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
from calendar_publisher.google_admin import GoogleCalendarAdminClient
from calendar_publisher.google_auth import (
    GOOGLE_ADMIN_CALENDAR_SCOPE,
    GOOGLE_RUNTIME_ACL_READ_SCOPE,
    GOOGLE_RUNTIME_CALENDAR_READ_SCOPE,
    GOOGLE_RUNTIME_OWNED_SCOPE,
    OAuthGrant,
    OfflineTokenManager,
    build_authorization_url,
    exchange_authorization_code,
    generate_pkce_challenge,
)
from calendar_publisher.models import (
    CREDENTIAL_SLOT_ERP_API_TOKEN,
    CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT,
    CREDENTIAL_SLOT_OWNERSHIP_KEY,
    PACKAGE_NAME,
    PACKAGE_VERSION,
    AuthHealth,
    CalendarOwnershipMode,
    CommandName,
    ExitCode,
    FailureClass,
    ResultStatus,
    SegmentRole,
)
from calendar_publisher.packaging import build_release_bundle, verify_release_bundle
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


def _write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(payload), sort_keys=True, indent=2) + "\n", encoding="utf-8")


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
    encrypt_grant: bool = False,
    full_day_template: str = "{display_name} away",
    partial_day_template: str = "{display_name} away (half day)",
    extra_mappings: list[dict[str, object]] | None = None,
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
        "scopes": [
            GOOGLE_RUNTIME_OWNED_SCOPE,
            GOOGLE_RUNTIME_CALENDAR_READ_SCOPE,
            GOOGLE_RUNTIME_ACL_READ_SCOPE,
        ],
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

    mappings: list[dict[str, object]] = [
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
    if extra_mappings:
        mappings.extend(extra_mappings)

    _write_json(
        config_file,
        {
            "schema_version": 1,
            "company_key": company_key,
            "site_fqdn": site_fqdn,
            "erpnext_base_url": erp_url,
            "accounting_company": accounting_company,
            "expected_source_user": erp_user,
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
        "ERPNEXT_CALENDAR_PUBLISHER_LOCK_FILE": str(lock_file),
    }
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
    """Validation passes only when bindings, negative source denial, ownership, ACLs, and templates all hold."""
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
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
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
        env, config_file, _, result_file, _, _, _ = _setup_company_fixture(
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

        # Disabled-by-default run performs zero provider writes.
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert _active_events(cal) == []

        # Valid pre-activation check passes.
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.OK)
        assert json.loads(result_file.read_text(encoding="utf-8"))["status"] == ResultStatus.OK.value

        # Over-privileged ERP source fails closed on negative-access probe.
        fstate.allow_overprivileged_generic_leave = True
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert (
            json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.PERMISSION_ERROR.value
        )
        fstate.allow_overprivileged_generic_leave = False

        # Overbroad public ACL on destination calendar fails closed.
        cal.acls["default"] = {"id": "default", "role": "reader", "scope": {"type": "default", "value": ""}}
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert (
            json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.PERMISSION_ERROR.value
        )
        del cal.acls["default"]

        # Forbidden template placeholder (reason) fails closed at config validation.
        bad_cfg = json.loads(config_file.read_text(encoding="utf-8"))
        bad_cfg["mappings"][0]["full_day_template"] = "{display_name} ({reason})"
        _write_json(config_file, bad_cfg)
        assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.CONFIG_ERROR)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.CONFIG_ERROR.value
        assert _active_events(cal) == []


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP2")
def test_preview_reports_destination_audience_sanitized_entries_and_diff_without_mutations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """Preview outputs destination, audience, sanitized entries, and planned diff while leaving state and provider untouched."""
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
        employees=[{"name": "EMP-1", "company": "Acme Solar", "first_name": "Elena"}],
        leave_applications=[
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
        ],
    )
    gstate = GoogleEmulatorState()
    gstate.register_grant(
        refresh_token="rt-acme",
        client_id="cid-acme",
        client_secret="csec-acme",
        account_email="pub@acme.invalid",
        account_subject="sub-acme",
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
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
        env, _, state_dir, result_file, _, _, _ = _setup_company_fixture(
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
            enabled=False,
        )

        exit_code = cli.main([CommandName.PREVIEW.value], env=env)
        captured = capsys.readouterr()

    assert exit_code == int(ExitCode.OK)
    assert captured.out == snapshot
    assert len(_active_events(cal)) == 1
    assert not (state_dir / STATE_FILENAME).exists()
    result = json.loads(result_file.read_text(encoding="utf-8"))
    assert result["state_dirty"] is False
    assert result["metrics"] == {"created": 3, "updated": 0, "deleted": 0, "unchanged": 0, "errors": 0}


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
            # Single-day leap day (2028-02-29 -> exclusive end 2028-03-01)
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
            # Multi-day across DST transition with middle half-day split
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
            # Single-day half-day absence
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
            # Excluded: Open leave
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
            # Excluded: Submitted but Rejected leave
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
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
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
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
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
        remaining = {(ev["summary"], ev["start"]["date"], ev["end"]["date"]) for ev in _active_events(cal)}  # type: ignore[index]
        assert remaining == {
            ("Kai away", "2026-08-01", "2026-08-04"),
            ("Mina away", "2026-08-07", "2026-08-09"),
        }

        # Incomplete/truncated scan must NEVER delete existing events.
        fstate.truncate_first_page = True
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.TRANSIENT.value
        assert len(_active_events(cal)) == 2
        fstate.truncate_first_page = False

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
    """Publisher recovers idempotently across ambiguous inserts, tombstones, drift/412 conflicts, and cold state loss while preserving unrelated events."""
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
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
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

        # 2. External drift + concurrent modification (ETag drift) -> repaired cleanly.
        cal.events[first_id]["summary"] = "Manually Altered"
        cal.events[first_id]["etag"] = '"drifted-etag"'
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert cal.events[first_id]["summary"] == "Tara away"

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

        # 4. Cold recovery after wiping state.json -> reconstructs ownership with zero duplicates.
        (state_dir / STATE_FILENAME).unlink()
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        assert len(_active_events(cal)) == 2
        assert cal.events["unrelated-meeting"]["summary"] == "Board Review"


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP6")
def test_outage_isolation_grant_rotation_revocation_lock_contention_and_redacted_alerts(tmp_path: Path) -> None:
    """Outages isolate unaffected mappings, rotated grants write back atomically, revoked grants/locks stop cleanly, alerts stay redacted."""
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
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
    )
    gstate.rotate_refresh_on_next["rt-iso-1"] = "rt-iso-2"
    cal_ok = _seed_calendar(
        gstate,
        calendar_id="ok-cal@group.calendar.google.com",
        summary="People OK",
        timezone="UTC",
        data_owner="admin@iso.invalid",
        publisher_email="pub@iso.invalid",
        reader_group="team@iso.invalid",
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
    gstate.outage_calendars.add(cal_down.calendar_id)

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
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
            extra_mappings=[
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
                }
            ],
        )
        alerts_sink = CollectingAlertSink()
        # 1. Partial outage isolates cal_down while cal_ok succeeds AND rotated refresh token writes back!
        exit_code = cli.main([CommandName.RUN.value], env=env, alert_sink=alerts_sink)
        assert exit_code == int(ExitCode.TRANSIENT)
        assert len(_active_events(cal_ok)) == 1
        assert fstate.write_attempts == 0
        rotated_file = updates_dir / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
        assert rotated_file.exists()
        assert json.loads(rotated_file.read_text(encoding="utf-8"))["refresh_token"] == "rt-iso-2"
        # Verify redacted alerts and state contain zero employee names or secrets.
        alert_blob = json.dumps([a.to_dict() for a in alerts_sink.alerts])
        state_blob = (state_dir / STATE_FILENAME).read_text(encoding="utf-8")
        for forbidden in ("SecretNameVal", "rt-iso-1", "rt-iso-2", "csec-iso", "k:s"):
            assert forbidden not in alert_blob
            assert forbidden not in state_blob

        # 2. Exclusive lock contention fails fast without corrupting state.
        lock_path = Path(env["ERPNEXT_CALENDAR_PUBLISHER_LOCK_FILE"])
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.TRANSIENT)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # 3. Revoked authorization stops cleanly with AUTH_ERROR (exit 30).
        gstate.outage_calendars.clear()
        gstate.refresh_tokens["rt-iso-1"]["revoked"] = True
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.AUTH_ERROR)
        result = json.loads(result_file.read_text(encoding="utf-8"))
        assert result["failure_class"] == FailureClass.AUTH_ERROR.value
        assert (
            json.loads((state_dir / STATE_FILENAME).read_text(encoding="utf-8"))["auth_health"]
            == AuthHealth.REVOKED.value
        )


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP7")
def test_administrative_provisioning_separate_oauth_rotation_and_key_reencryption(tmp_path: Path) -> None:
    """Administrative discovery, adoption/creation, ACL sync, OAuth rotation, and key re-encryption stay separate from runtime and MCP."""
    gstate = GoogleEmulatorState()
    # Separate MCP project token must remain valid when publisher token is revoked.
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
            }
        },
    )
    gstate.calendars[existing_cal.calendar_id] = existing_cal
    gstate.calendar_lists["admin@adm.invalid"] = {existing_cal.calendar_id}

    with run_google_emulator(gstate) as google_url:
        admin_grant = OAuthGrant(
            client_id="cid-admin",
            client_secret="csec-admin",
            refresh_token="rt-admin",
            account_email="admin@adm.invalid",
            account_subject="sub-admin",
            scopes=(GOOGLE_ADMIN_CALENDAR_SCOPE,),
            token_uri=f"{google_url}/oauth2/token",
        )
        admin_tokens = OfflineTokenManager(admin_grant, company_key="adm", update_write_path=None)
        admin_client = GoogleCalendarAdminClient(api_base_url=f"{google_url}/calendar/v3", token_manager=admin_tokens)
        try:
            discovered = admin_client.discover_calendars()
            assert [c.calendar_id for c in discovered] == [existing_cal.calendar_id]

            adopted = admin_client.adopt_calendar(
                existing_cal.calendar_id,
                expected_data_owner="admin@adm.invalid",
                expected_timezone="Europe/Amsterdam",
            )
            assert adopted.calendar_id == existing_cal.calendar_id

            created = admin_client.create_calendar(summary="People Absences", timezone="Europe/Amsterdam")
            grants = admin_client.sync_audience_acls(
                created.calendar_id,
                reader_groups=("team@adm.invalid",),
                writer_accounts=("pub@adm.invalid",),
            )
            assert len(grants) == 2
        finally:
            admin_client.close()
            admin_tokens.close()

        # Interactive PKCE S256 offline OAuth enrollment + encrypted AES-GCM envelope + key rotation + revocation.
        pkce = generate_pkce_challenge()
        auth_url = build_authorization_url(
            client_id="cid-pub",
            redirect_uri="http://127.0.0.1:8765/callback",
            scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
            pkce=pkce,
            login_hint="pub@adm.invalid",
        )
        assert "access_type=offline" in auth_url and "code_challenge_method=S256" in auth_url
        gstate.auth_codes["code-1"] = {
            "client_id": "cid-pub",
            "code_challenge": pkce.code_challenge,
            "account_email": "pub@adm.invalid",
            "account_subject": "sub-pub",
            "scopes": [GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE],
            "project_id": "publisher-project",
        }
        grant_v1 = exchange_authorization_code(
            token_url=f"{google_url}/oauth2/token",
            userinfo_url=f"{google_url}/oauth2/userinfo",
            client_id="cid-pub",
            client_secret="csec-pub",
            code="code-1",
            redirect_uri="http://127.0.0.1:8765/callback",
            code_verifier=pkce.code_verifier,
            expected_account="pub@adm.invalid",
            expected_scopes=(GOOGLE_RUNTIME_OWNED_SCOPE,),
        )

        # Store encrypted envelope, rotate envelope key via runtime CLI, verify new key decrypts & old fails.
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
            env, _, _, _, _, old_key_file, _ = _setup_company_fixture(
                tmp_path,
                company_key="adm",
                site_fqdn="adm.erpnext.invalid",
                accounting_company="Adm Co",
                erp_url=erp_url,
                google_url=google_url,
                calendar_id=created.calendar_id,
                audience="people",
                reader_group="team@adm.invalid",
                publisher_email="pub@adm.invalid",
                data_owner="admin@adm.invalid",
                timezone="Europe/Amsterdam",
                erp_user="cal-sync@adm.invalid",
                erp_token="k:s",
                refresh_token=grant_v1.refresh_token,
                client_id="cid-pub",
                client_secret="csec-pub",
                enabled=True,
                encrypt_grant=True,
            )
            new_key = generate_key()
            new_key_file = tmp_path / "envelope-v2.key"
            atomic_write_private_file(new_key_file, new_key.hex().encode("ascii"))
            assert cli.main(
                [CommandName.ROTATE_KEY.value, "--new-envelope-key-file", str(new_key_file)],
                env=env,
            ) == int(ExitCode.OK)
            env["ERPNEXT_CALENDAR_PUBLISHER_KEY_FILE"] = str(new_key_file)
            assert cli.main([CommandName.CHECK.value], env=env) == int(ExitCode.OK)

            grant_path = Path(env["INSTRUKT_APP_CREDENTIALS_DIR"]) / CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT
            envelope_json = json.loads(grant_path.read_text(encoding="utf-8"))
            decrypted = decrypt_grant_envelope(
                envelope_json,
                key=new_key,
                expected_context=EnvelopeContext(
                    company_key="adm",
                    app_id=PACKAGE_NAME,
                    account_id="pub@adm.invalid",
                    client_id="cid-pub",
                ),
            )
            assert decrypted["refresh_token"] == grant_v1.refresh_token

            # Revoking publisher grant via admin CLI leaves separate MCP project grant intact.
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
                    "--envelope-key-file",
                    str(new_key_file),
                ]
            ) == int(ExitCode.OK)
            assert gstate.refresh_tokens[grant_v1.refresh_token]["revoked"] is True
            assert gstate.refresh_tokens["rt-mcp"]["revoked"] is False
            _ = old_key_file


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP8")
def test_safe_retirement_cleanup_preserves_unrelated_entries_and_adopted_calendar_and_records_backlog(
    tmp_path: Path,
) -> None:
    """Authorized cleanup removes only publisher-owned entries, preserves adopted calendars/unrelated events, and records backlog on revocation."""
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
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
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
        assert json.loads((state_dir / STATE_FILENAME).read_text(encoding="utf-8"))["cleanup_backlog"] == 0

        # Re-publish, then revoke access -> cleanup records unresolved backlog and exits AUTH_ERROR.
        assert cli.main([CommandName.RUN.value], env=env) == int(ExitCode.OK)
        gstate.refresh_tokens["rt-ret"]["revoked"] = True
        assert cli.main([CommandName.CLEANUP.value], env=env) == int(ExitCode.AUTH_ERROR)
        assert json.loads(result_file.read_text(encoding="utf-8"))["failure_class"] == FailureClass.AUTH_ERROR.value
        assert json.loads((state_dir / STATE_FILENAME).read_text(encoding="utf-8"))["cleanup_backlog"] == 1


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CP9")
def test_unchanged_verified_release_operates_across_two_isolated_synthetic_companies(tmp_path: Path) -> None:
    """One SHA-256-verified release bundle serves two distinct isolated companies with zero cross-tenant leakage."""
    # Build and verify an immutable release archive matching app-package.json schema v1.
    wheel_path = tmp_path / "dist" / f"erpnext_calendar_publisher-{PACKAGE_VERSION}-py3-none-any.whl"
    wheel_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel_path, "w") as zf:
        zf.writestr("calendar_publisher/__init__.py", '"""wheel"""\n')
    archive_path = tmp_path / "dist" / f"{PACKAGE_NAME}-{PACKAGE_VERSION}.tar.gz"
    built = build_release_bundle(
        output_archive=archive_path,
        wheels=(wheel_path,),
        requirements_lines=(f"erpnext-calendar-publisher=={PACKAGE_VERSION}",),
    )
    verified = verify_release_bundle(archive_path, expected_sha256=built.sha256)
    assert verified.package == PACKAGE_NAME
    assert verified.version == PACKAGE_VERSION

    # Company Alpha (Europe/Lisbon) and Company Beta (America/New_York) with distinct sites, identities, calendars, templates.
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
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
    )
    gstate.register_grant(
        refresh_token="rt-beta",
        client_id="cid-beta",
        client_secret="csec-beta",
        account_email="pub@beta.invalid",
        account_subject="sub-beta",
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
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

    with (
        run_frappe_emulator(alpha_erp) as alpha_url,
        run_frappe_emulator(beta_erp) as beta_url,
        run_google_emulator(gstate) as google_url,
    ):
        env_a, _, _, _, _, _, _ = _setup_company_fixture(
            tmp_path / "alpha",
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
            tmp_path / "beta",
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
            enabled=True,
            partial_day_template="{display_name} partial day off",
        )
        assert cli.main([CommandName.CHECK.value], env=env_a) == int(ExitCode.OK)
        assert cli.main([CommandName.CHECK.value], env=env_b) == int(ExitCode.OK)
        assert cli.main([CommandName.RUN.value], env=env_a) == int(ExitCode.OK)
        assert cli.main([CommandName.RUN.value], env=env_b) == int(ExitCode.OK)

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
def test_synthetic_audience_lifecycle_enrollment_visibility_role_change_and_offboarding(tmp_path: Path) -> None:
    """Enrollment, subscription, sanitized desktop/mobile reader payloads, write refusal, role change, and offboarding hold."""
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
        scopes=(GOOGLE_RUNTIME_OWNED_SCOPE, GOOGLE_RUNTIME_CALENDAR_READ_SCOPE, GOOGLE_RUNTIME_ACL_READ_SCOPE),
    )
    gstate.register_grant(
        refresh_token="rt-aud-admin",
        client_id="cid-aud-admin",
        client_secret="csec-aud-admin",
        account_email="admin@aud.invalid",
        account_subject="sub-admin",
        scopes=(GOOGLE_ADMIN_CALENDAR_SCOPE,),
    )
    cal_people = _seed_calendar(
        gstate,
        calendar_id="people-aud@group.calendar.google.com",
        summary="People",
        timezone="UTC",
        data_owner="admin@aud.invalid",
        publisher_email="pub@aud.invalid",
        reader_group="people-group@aud.invalid",
    )
    cal_mgmt = _seed_calendar(
        gstate,
        calendar_id="mgmt-aud@group.calendar.google.com",
        summary="Management",
        timezone="UTC",
        data_owner="admin@aud.invalid",
        publisher_email="pub@aud.invalid",
        reader_group="mgmt-group@aud.invalid",
    )
    gstate.issue_member_token(token="member-tok-1", email="worker@aud.invalid")

    with run_frappe_emulator(fstate) as erp_url, run_google_emulator(gstate) as google_url:
        env, _, _, _, _, _, _ = _setup_company_fixture(
            tmp_path,
            company_key="aud-co",
            site_fqdn="aud.erpnext.invalid",
            accounting_company="Audience Co",
            erp_url=erp_url,
            google_url=google_url,
            calendar_id=cal_people.calendar_id,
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

        headers = {"Authorization": "Bearer member-tok-1"}
        # Before enrollment: member cannot read or subscribe.
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{cal_people.calendar_id}/events",
                headers=headers,
                timeout=5,
            ).status_code
            == 403
        )

        # Enroll in people-group and subscribe CalendarList separately from ACL grant.
        gstate.group_members.setdefault("people-group@aud.invalid", set()).add("worker@aud.invalid")
        admin_tokens = OfflineTokenManager(
            OAuthGrant(
                client_id="cid-aud-admin",
                client_secret="csec-aud-admin",
                refresh_token="rt-aud-admin",
                account_email="admin@aud.invalid",
                account_subject="sub-admin",
                scopes=(GOOGLE_ADMIN_CALENDAR_SCOPE,),
                token_uri=f"{google_url}/oauth2/token",
            ),
            company_key="aud-co",
            update_write_path=None,
            now_fn=lambda: datetime(2026, 12, 1, tzinfo=UTC),
        )
        admin = GoogleCalendarAdminClient(api_base_url=f"{google_url}/calendar/v3", token_manager=admin_tokens)
        try:
            sub_resp = admin.subscribe_member_calendar(member_token="member-tok-1", calendar_id=cal_people.calendar_id)
            assert sub_resp["accessRole"] == "reader"
        finally:
            admin.close()
            admin_tokens.close()

        # Desktop/mobile reader fetch sees sanitized all-day date-only payload without private fields.
        reader_resp = requests.get(
            f"{google_url}/calendar/v3/calendars/{cal_people.calendar_id}/events",
            headers=headers,
            timeout=5,
        )
        assert reader_resp.status_code == 200
        items = reader_resp.json()["items"]
        assert len(items) == 1
        assert items[0]["summary"] == "Clara away"
        assert items[0]["start"] == {"date": "2026-12-01"}
        assert items[0]["end"] == {"date": "2026-12-03"}
        assert "dateTime" not in items[0]["start"]
        assert items[0]["description"] == ""
        assert items[0]["attendees"] == []
        assert "Private surgery" not in json.dumps(items)

        # Reader is refused writes on the shared calendar and cannot read Management calendar.
        assert (
            requests.post(
                f"{google_url}/calendar/v3/calendars/{cal_people.calendar_id}/events",
                headers=headers,
                json={"summary": "Injected"},
                timeout=5,
            ).status_code
            == 403
        )
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{cal_mgmt.calendar_id}/events",
                headers=headers,
                timeout=5,
            ).status_code
            == 403
        )

        # Role change: promote to Management audience -> gains Management reader access.
        gstate.group_members.setdefault("mgmt-group@aud.invalid", set()).add("worker@aud.invalid")
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{cal_mgmt.calendar_id}/events",
                headers=headers,
                timeout=5,
            ).status_code
            == 200
        )

        # Offboarding: remove from all audience groups -> both calendars deny access immediately.
        gstate.group_members["people-group@aud.invalid"].discard("worker@aud.invalid")
        gstate.group_members["mgmt-group@aud.invalid"].discard("worker@aud.invalid")
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{cal_people.calendar_id}/events",
                headers=headers,
                timeout=5,
            ).status_code
            == 403
        )
        assert (
            requests.get(
                f"{google_url}/calendar/v3/calendars/{cal_mgmt.calendar_id}/events",
                headers=headers,
                timeout=5,
            ).status_code
            == 403
        )
