"""Scenario-bound functional acceptance tests for the calendar catalogue (UC-CC1 through UC-CC13)."""

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from calendar_publisher import cli
from calendar_publisher.models import CommandName, ExitCode, FailureClass, MappingKind, ResultStatus
from syrupy.assertion import SnapshotAssertion

from tests.calendar_publisher.emulators import (
    FrappeEmulatorState,
    GoogleEmulatorState,
    run_frappe_emulator,
    run_google_emulator,
)
from tests.calendar_publisher.test_absence_publication import (
    DEFAULT_ADOPTED_SCOPES,
    ERP_ROLE,
    _active_events,
    _seed_calendar,
    _setup_company_fixture,
    _write_json,
)

SPEC_ID = "project/erpnext-ops/spec/feature/calendar-publisher/calendar-catalogue"
Row = dict[str, object]


@dataclass
class Catalogue:
    """One synthetic company with a granted source, a mapping and a calendar per entry in `sources`."""

    company: str
    domain: str
    erp: FrappeEmulatorState
    google: GoogleEmulatorState
    env: dict[str, str]
    config_file: Path
    result_file: Path

    @property
    def records(self) -> dict[str, list[Row]]:
        return self.erp.records

    @property
    def grants(self) -> dict[str, Any]:
        granted: dict[str, Any] = self.erp.bindings[f"calendar@{self.domain}"]["sources"]
        return granted

    def record(self, doctype: str, name: str) -> Row:
        return next(row for row in self.records[doctype] if row["name"] == name)

    def execute(self, command: CommandName, *args: str) -> ExitCode:
        return ExitCode(cli.main([command.value, *args], env=self.env))

    def result(self) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads(self.result_file.read_text(encoding="utf-8"))
        return loaded

    def publish(self) -> dict[str, int]:
        """Run once, expect success, and return the operation counts."""
        assert self.execute(CommandName.RUN) is ExitCode.OK
        metrics: dict[str, int] = self.result()["metrics"]
        return metrics

    def events(self, calendar: str) -> list[dict[str, Any]]:
        """Return what readers of a calendar see, in date order."""

        def _start(event: Mapping[str, Any]) -> tuple[str, str]:
            return str(event["start"].get("date") or event["start"]["dateTime"]), str(event["summary"])

        return sorted(_active_events(self.google.calendars[f"{calendar}@{self.domain}"]), key=_start)

    def shown(self, calendar: str) -> list[dict[str, Any]]:
        return [
            {key: event[key] for key in ("summary", "description", "start", "end")} for event in self.events(calendar)
        ]

    def events_by_key(self, calendar: str) -> dict[str, dict[str, Any]]:
        """Return active managed events keyed by their opaque logical_key (preserving same-day entries)."""
        return {
            str(event["extendedProperties"]["private"]["logical_key"]): event
            for event in self.events(calendar)
            if isinstance(event.get("extendedProperties"), Mapping)
            and isinstance(event["extendedProperties"].get("private"), Mapping)
            and event["extendedProperties"]["private"].get("logical_key")
        }

    def ids(self, calendar: str) -> dict[str, str]:
        """Return the provider event ID by start."""
        return {
            str(event["start"].get("date") or event["start"]["dateTime"]): str(event["id"])
            for event in self.events(calendar)
        }

    def configure(self, change: Mapping[str, Any], *, mapping_id: str) -> None:
        config = json.loads(self.config_file.read_text(encoding="utf-8"))
        next(m for m in config["mappings"] if m["mapping_id"] == mapping_id).update(change)
        _write_json(self.config_file, config)


@contextmanager
def _catalogue(
    root: Path,
    *,
    sources: Mapping[str, Mapping[str, Any]],
    records: dict[str, list[Row]],
    key: str = "harbour",
    time_zone: str = "Europe/Amsterdam",
    today: str = "2026-03-01",
    shared_calendar: str | None = None,
    page_size: int = 100,
    provider: GoogleEmulatorState | None = None,
) -> Iterator[Catalogue]:
    root.mkdir(parents=True, exist_ok=True)
    domain, company = f"{key}.invalid", f"{key.title()} BV"
    publisher, owner = f"publisher@{domain}", f"owner@{domain}"
    calendars = {source: shared_calendar or source for source in sources}
    erp = FrappeEmulatorState(
        site_fqdn=f"erp.{domain}",
        users={f"{key}:secret": (f"calendar@{domain}", {ERP_ROLE})},
        bindings={
            f"calendar@{domain}": {
                "company": company,
                "site_fqdn": f"erp.{domain}",
                "display_name_field": "first_name",
                "absences": False,
                "sources": {
                    source: {"reader_groups": [f"{calendars[source]}-readers@{domain}"], **grant}
                    for source, grant in sources.items()
                },
            }
        },
        records={"Company": [{"name": company}], **records},
        time_zone=time_zone,
        today=today,
    )
    google = provider or GoogleEmulatorState()
    google.register_grant(
        refresh_token=f"refresh-{key}",
        client_id=f"client-{key}",
        client_secret=f"client-secret-{key}",
        account_email=publisher,
        account_subject=f"subject-{key}",
        scopes=DEFAULT_ADOPTED_SCOPES,
    )
    for calendar in sorted(set(calendars.values())):
        _seed_calendar(
            google,
            calendar_id=f"{calendar}@{domain}",
            summary=calendar,
            timezone=time_zone,
            data_owner=owner,
            publisher_email=publisher,
            reader_group=f"{calendar}-readers@{domain}",
        )
    mappings: list[dict[str, object]] = [
        {
            "mapping_id": source,
            "kind": grant["kind"],
            "enabled": True,
            "source": source,
            "destination": {
                "calendar_id": f"{calendars[source]}@{domain}",
                "audience": calendars[source],
                "ownership_mode": "owned",
                "expected_data_owner": owner,
                "expected_reader_groups": [f"{calendars[source]}-readers@{domain}"],
                "expected_writer_accounts": [publisher],
                "allowed_owner_accounts": [owner],
            },
        }
        for source, grant in sources.items()
    ]
    with run_frappe_emulator(erp) as erp_url, run_google_emulator(google) as google_url:
        env, config_file, _, result_file, *_ = _setup_company_fixture(
            root,
            company_key=key,
            site_fqdn=f"erp.{domain}",
            accounting_company=company,
            erp_url=erp_url,
            google_url=google_url,
            calendar_id="",
            audience="",
            reader_group="",
            publisher_email=publisher,
            data_owner=owner,
            timezone=time_zone,
            erp_user=f"calendar@{domain}",
            erp_token=f"{key}:secret",
            refresh_token=f"refresh-{key}",
            client_id=f"client-{key}",
            client_secret=f"client-secret-{key}",
            mappings_override=mappings,
            page_size=page_size,
        )
        yield Catalogue(company, domain, erp, google, env, config_file, result_file)


def _project(name: str, **values: object) -> Row:
    return {
        "name": name,
        "project_name": f"{name} title",
        "company": "Harbour BV",
        "status": "Open",
        "is_active": "Yes",
        "project_type": "Installation",
        "customer": None,
        "expected_start_date": "2026-04-06",
        "expected_end_date": "2026-04-10",
        **values,
    }


def _task(name: str, **values: object) -> Row:
    return {
        "name": name,
        "subject": f"{name} subject",
        "company": "Harbour BV",
        "status": "Open",
        "type": "Site work",
        "is_group": 0,
        "is_template": 0,
        "project": None,
        "exp_start_date": None,
        "exp_end_date": None,
        **values,
    }


def _todo(name: str, **values: object) -> Row:
    return {
        "name": name,
        "description": "Private remark about the customer",
        "status": "Open",
        "date": "2026-04-08",
        "allocated_to": "noor@harbour.invalid",
        "reference_type": "Sales Order",
        "reference_name": "SO-1",
        **values,
    }


def _event(name: str, **values: object) -> Row:
    return {
        "name": name,
        "subject": f"{name} subject",
        "description": "Private agenda",
        "status": "Open",
        "event_type": "Public",
        "event_category": "Meeting",
        "pulled_from_google_calendar": 0,
        "sync_with_google_calendar": 0,
        "starts_on": "2026-03-10 09:30:00",
        "ends_on": "2026-03-10 10:30:00",
        "all_day": 0,
        "repeat_this_event": 0,
        **values,
    }


def _invoice(name: str, *, party: str, outstanding: float, **values: object) -> Row:
    return {
        "name": name,
        "customer_name": party,
        "supplier_name": party,
        "company": "Harbour BV",
        "docstatus": 1,
        "is_return": 0,
        "status": "Unpaid",
        "due_date": "2026-04-30",
        "outstanding_amount": outstanding,
        "currency": "EUR",
        "party_account_currency": "EUR",
        "conversion_rate": 1,
        "on_hold": 0,
        "release_date": None,
        **values,
    }


def _instalment(name: str, invoice: str, doctype: str, idx: int, due: str, outstanding: float) -> Row:
    return {
        "name": name,
        "parent": invoice,
        "parenttype": doctype,
        "idx": idx,
        "due_date": due,
        "outstanding": outstanding,
    }


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC1")
def test_closure_calendar_shows_only_the_dates_the_company_chose(tmp_path: Path, snapshot: SnapshotAssertion) -> None:
    def _holiday(name: str, day: str, description: str, *, weekly_off: int = 0, half: int = 0) -> Row:
        return {
            "name": name,
            "parent": "Netherlands 2026",
            "parenttype": "Holiday List",
            "holiday_date": day,
            "description": description,
            "weekly_off": weekly_off,
            "is_half_day": half,
        }

    sources = {
        "closures": {
            "kind": MappingKind.COMPANY_CLOSURE,
            "select": {
                "holiday_lists": ["Netherlands 2026"],
                "closed_on": ["2026-04-06", "2026-12-24", "2026-12-25"],
            },
            "details": ["title"],
        }
    }
    records: dict[str, list[Row]] = {
        "Holiday List": [{"name": "Netherlands 2026"}],
        "Holiday": [
            _holiday("h-sunday", "2026-04-05", "Sunday", weekly_off=1),
            _holiday(
                "h-easter", "2026-04-06", "<div><!-- internal:\n call office first --></div><div>Easter Monday</div>"
            ),
            _holiday("h-worked", "2026-05-05", "Liberation Day"),
            _holiday("h-eve", "2026-12-24", "Christmas Eve", half=1),
            _holiday("h-christmas", "2026-12-25", "Christmas Day"),
        ],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        assert catalogue.publish()["created"] == 3
        assert catalogue.shown("closures") == snapshot

        catalogue.records["Holiday"].remove(catalogue.record("Holiday", "h-easter"))
        assert catalogue.publish()["deleted"] == 1
        assert sorted(catalogue.ids("closures")) == ["2026-12-24", "2026-12-25"]


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC2")
def test_project_calendar_shows_and_follows_only_selected_projects(tmp_path: Path, snapshot: SnapshotAssertion) -> None:
    sources = {
        "projects": {
            "kind": MappingKind.PROJECT_TIMELINE,
            "select": {"project_types": ["Installation"]},
            "details": ["title", "party"],
        }
    }
    records: dict[str, list[Row]] = {
        "Customer": [{"name": "CUST-1", "customer_name": "Quay Works"}],
        "Employee Onboarding": [{"name": "ONB-1", "project": "PROJ-JOINER"}],
        "Project": [
            _project("PROJ-1", customer="CUST-1"),
            _project("PROJ-2", expected_start_date="2026-05-04", expected_end_date="2026-05-04"),
            _project("PROJ-INTERNAL", project_type="Internal"),
            _project("PROJ-FOREIGN", company="Another BV"),
            _project("PROJ-JOINER"),
        ],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        catalogue.publish()
        assert catalogue.shown("projects") == snapshot
        before = catalogue.ids("projects")

        catalogue.record("Project", "PROJ-1").update(expected_start_date="2026-04-13", expected_end_date="2026-04-17")
        catalogue.record("Project", "PROJ-2").update(status="Completed")
        metrics = catalogue.publish()
        assert (metrics["updated"], metrics["deleted"], metrics["created"]) == (1, 1, 0)
        assert catalogue.ids("projects") == {"2026-04-13": before["2026-04-06"]}


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC3")
def test_task_calendar_separates_planned_work_from_deadlines(tmp_path: Path, snapshot: SnapshotAssertion) -> None:
    sources = {
        "tasks": {
            "kind": MappingKind.TASK,
            "select": {"task_types": ["Site work"], "parts": ["work", "deadline"]},
            "details": ["title", "project", "assignee"],
        }
    }
    records: dict[str, list[Row]] = {
        "Employee": [
            {"name": "EMP-1", "user_id": "noor@harbour.invalid", "company": "Harbour BV", "first_name": "Noor"},
            {"name": "EMP-2", "user_id": "sam@harbour.invalid", "company": "Harbour BV", "first_name": "Sam"},
        ],
        "Project": [_project("PROJ-1", project_name="Harbour Roof")],
        "Task": [
            _task(
                "TASK-CLOCK",
                subject="Mount roof rails",
                project="PROJ-1",
                exp_start_date="2026-04-06 08:00:00",
                exp_end_date="2026-04-06 12:30:00",
            ),
            _task(
                "TASK-DAYS",
                subject="Inspect valve <DN50 wiring",
                exp_start_date="2026-04-07 00:00:00",
                exp_end_date="2026-04-09 00:00:00",
            ),
            _task(
                "TASK-DUE",
                subject="Submit handover < 3dprint@studio.invalid > &lt; 4sales@studio.invalid, 5ops@studio.invalid &gt;",
                exp_end_date="2026-04-15 00:00:00",
            ),
            _task("TASK-OFFICE", type="Office", exp_end_date="2026-04-16 00:00:00"),
        ],
        "ToDo": [
            # Undated open assignments on a task still resolve its assignees.
            _todo(
                "todo-task-1",
                date=None,
                allocated_to="sam@harbour.invalid",
                reference_type="Task",
                reference_name="TASK-CLOCK",
            ),
            _todo(
                "todo-task-2",
                date=None,
                allocated_to="noor@harbour.invalid",
                reference_type="Task",
                reference_name="TASK-CLOCK",
            ),
            # Assignee without an Employee record never leaks an email or login into the title.
            _todo(
                "todo-task-unlisted",
                date=None,
                allocated_to="unlisted@harbour.invalid",
                reference_type="Task",
                reference_name="TASK-DAYS",
            ),
        ],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        catalogue.publish()
        assert catalogue.shown("tasks") == snapshot(name="initial")
        before_ids = {lkey: str(ev["id"]) for lkey, ev in catalogue.events_by_key("tasks").items()}
        tasks_dump = json.dumps(catalogue.events("tasks"))
        assert "unlisted@harbour.invalid" not in tasks_dump
        assert "3dprint@studio.invalid" not in tasks_dump
        assert "4sales@studio.invalid" not in tasks_dump
        assert "5ops@studio.invalid" not in tasks_dump

        # Updating subject and assignee updates both managed entries in place without duplicates.
        catalogue.record("Task", "TASK-CLOCK").update(subject="Mount remaining 8 panels")
        catalogue.record("ToDo", "todo-task-2").update(status="Closed")
        metrics = catalogue.publish()
        assert (metrics["created"], metrics["updated"], metrics["deleted"], metrics["unchanged"]) == (0, 2, 0, 3)
        after_ids = {lkey: str(ev["id"]) for lkey, ev in catalogue.events_by_key("tasks").items()}
        assert after_ids == before_ids
        assert catalogue.shown("tasks") == snapshot(name="updated")
        assert catalogue.publish() == {"created": 0, "updated": 0, "deleted": 0, "unchanged": 5, "errors": 0}

        # Withholding title while permitting project keeps the project recognisable as a project on both work and deadline.
        catalogue.grants["tasks"]["details"] = ["project", "assignee"]
        catalogue.publish()
        assert catalogue.shown("tasks") == snapshot(name="title withheld with project")
        assert {lkey: str(ev["id"]) for lkey, ev in catalogue.events_by_key("tasks").items()} == before_ids

        catalogue.grants["tasks"]["details"] = ["title", "project", "assignee"]
        catalogue.publish()
        catalogue.record("Task", "TASK-CLOCK").update(status="Completed")
        assert catalogue.publish()["deleted"] == 2
        assert sorted(catalogue.ids("tasks")) == ["2026-04-07", "2026-04-09", "2026-04-15"]


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC4")
def test_assignment_calendar_never_shows_todo_text_or_personnel_records(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], snapshot: SnapshotAssertion
) -> None:
    sources = {
        "assignments": {
            "kind": MappingKind.TODO_ASSIGNMENT,
            "select": {"reference_doctypes": ["Task", "Lead", "Project", "Sales Order", "Quotation"]},
            "details": ["title", "party", "project", "assignee", "reference"],
            "links": True,
        }
    }
    records: dict[str, list[Row]] = {
        "Employee": [
            {"name": "EMP-1", "user_id": "noor@harbour.invalid", "company": "Harbour BV", "first_name": "Noor"},
            {"name": "EMP-2", "user_id": "sam@harbour.invalid", "company": "Harbour BV", "first_name": "Sam"},
        ],
        "Employee Onboarding": [{"name": "ONB-1", "project": "PROJ-JOINER"}],
        "Project": [
            _project("PROJ-1", project_name="Harbour Roof"),
            _project("PROJ-JOINER", project_name="Joiner Onboarding"),
        ],
        "Task": [
            _task("TASK-1", subject="Mount remaining 8 panels", project="PROJ-1"),
            _task("TASK-2", subject="Keep pressure < 5 bar and > 2 bar"),
            _task("TASK-3", subject="Check valve <DN50 <!urgent before Friday"),
            _task(
                "TASK-4",
                subject=(
                    "Follow up < joost@studio.invalid> <3dprint@studio.invalid > "
                    "<2hal@studio.invalid, 4hal@studio.invalid> &lt; nel@studio.invalid &gt; on permit"
                ),
            ),
            _task("TASK-JOINER", subject="Prepare badge", project="PROJ-JOINER"),
        ],
        "Lead": [
            {
                "name": "LEAD-1",
                "company": "Harbour BV",
                "company_name": "Quay Solar",
                "first_name": "Iris",
                "last_name": "Voss",
            },
            {
                "name": "LEAD-2",
                "company": "Harbour BV",
                "company_name": "",
                "first_name": "Samira",
                "middle_name": "",
                "last_name": "Costa",
            },
            # Email-only lead: ERPNext v16.64.1 before_insert copies the email local part into first_name too.
            {
                "name": "LEAD-EMAIL",
                "company": "Harbour BV",
                "company_name": "",
                "first_name": "private.lead",
                "middle_name": "",
                "last_name": "",
                "email_id": "private.lead@customer.invalid",
                "lead_name": "private.lead",
                "title": "private.lead",
            },
            # Inbox-created lead without sender display name: ERPNext stores the full email address in first_name.
            {
                "name": "LEAD-INBOX",
                "company": "Harbour BV",
                "company_name": "",
                "first_name": "inbox.sender@customer.invalid",
                "middle_name": "",
                "last_name": "",
                "email_id": "inbox.sender@customer.invalid",
                "lead_name": "inbox.sender@customer.invalid",
                "title": "inbox.sender@customer.invalid",
            },
        ],
        "Sales Order": [
            {"name": "SO-1", "company": "Harbour BV", "customer_name": "Quay Works", "project": "PROJ-1"},
            {"name": "SO-2", "company": "Harbour BV", "customer_name": "Quay Works", "project": None},
            {"name": "SO-JOINER", "company": "Harbour BV", "customer_name": "Internal HR", "project": "PROJ-JOINER"},
            {"name": "SO-FOREIGN", "company": "Another BV", "customer_name": "Foreign Co", "project": None},
        ],
        "Quotation": [
            {
                "name": "QTN-1",
                "company": "Harbour BV",
                "quotation_to": "Lead",
                "party_name": "LEAD-EMAIL",
                "customer_name": "private.lead",
            }
        ],
        "ToDo": [
            _todo("todo-task-1", reference_type="Task", reference_name="TASK-1", date="2026-04-06"),
            _todo(
                "todo-task-2",
                reference_type="Task",
                reference_name="TASK-2",
                date="2026-04-07",
                allocated_to="unlisted@harbour.invalid",
            ),
            _todo("todo-task-3", reference_type="Task", reference_name="TASK-3", date="2026-04-07"),
            _todo("todo-task-4", reference_type="Task", reference_name="TASK-4", date="2026-04-07"),
            _todo("todo-lead-1", reference_type="Lead", reference_name="LEAD-1", date="2026-04-08"),
            _todo(
                "todo-lead-2",
                reference_type="Lead",
                reference_name="LEAD-2",
                date="2026-04-08",
                allocated_to="unlisted@harbour.invalid",
            ),
            _todo("todo-lead-email", reference_type="Lead", reference_name="LEAD-EMAIL", date="2026-04-09"),
            _todo("todo-lead-inbox", reference_type="Lead", reference_name="LEAD-INBOX", date="2026-04-09"),
            _todo("todo-proj-1", reference_type="Project", reference_name="PROJ-1", date="2026-04-10"),
            # Two same-day Sales Orders for the same customer must remain distinguishable without collapsing.
            _todo("todo-so-1", reference_type="Sales Order", reference_name="SO-1", date="2026-04-11"),
            _todo("todo-so-2", reference_type="Sales Order", reference_name="SO-2", date="2026-04-11"),
            _todo("todo-qtn-email", reference_type="Quotation", reference_name="QTN-1", date="2026-04-12"),
            # Excluded records: foreign company, personnel-project task/order, Employee, unlinked.
            _todo("todo-foreign", reference_type="Sales Order", reference_name="SO-FOREIGN"),
            _todo("todo-joiner-task", reference_type="Task", reference_name="TASK-JOINER"),
            _todo("todo-joiner-so", reference_type="Sales Order", reference_name="SO-JOINER"),
            _todo("todo-staff", reference_type="Employee", reference_name="EMP-1"),
            _todo("todo-loose", reference_type=None, reference_name=None),
        ],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        catalogue.google.calendars[f"assignments@{catalogue.domain}"].events["by-hand"] = {
            "id": "by-hand",
            "etag": '"by-hand"',
            "status": "confirmed",
            "summary": "Team standup",
            "description": "",
            "start": {"date": "2026-04-08"},
            "end": {"date": "2026-04-09"},
        }
        capsys.readouterr()
        assert catalogue.execute(CommandName.PREVIEW) is ExitCode.OK
        preview_out = capsys.readouterr().out
        assert preview_out == snapshot(name="preview")

        assert catalogue.publish()["created"] == 12
        shown_full = [ev for ev in catalogue.shown("assignments") if ev["summary"] != "Team standup"]
        assert shown_full == snapshot(name="full details")
        raw_dump = json.dumps(catalogue.events("assignments")) + preview_out
        for forbidden in (
            "Private remark",
            "private.lead",
            "inbox.sender",
            "joost@studio.invalid",
            "3dprint@studio.invalid",
            "2hal@studio.invalid",
            "4hal@studio.invalid",
            "nel@studio.invalid",
            "unlisted@harbour.invalid",
            "Joiner Onboarding",
            "Prepare badge",
            "Internal HR",
            "Foreign Co",
        ):
            assert forbidden not in raw_dump

        before_ids = {lkey: str(ev["id"]) for lkey, ev in catalogue.events_by_key("assignments").items()}
        assert len(before_ids) == 12
        assert len(set(before_ids.values())) == 12

        # Legacy deployed grant (assignee + reference only): no implicit linked-record disclosure, still distinguishable.
        catalogue.grants["assignments"]["details"] = ["assignee", "reference"]
        legacy_metrics = catalogue.publish()
        assert (legacy_metrics["updated"], legacy_metrics["unchanged"]) == (9, 3)
        shown_legacy = [ev for ev in catalogue.shown("assignments") if ev["summary"] != "Team standup"]
        assert shown_legacy == snapshot(name="legacy details")
        assert {lkey: str(ev["id"]) for lkey, ev in catalogue.events_by_key("assignments").items()} == before_ids
        assert "Mount remaining 8 panels" not in json.dumps(shown_legacy)
        assert "Quay Solar" not in json.dumps(shown_legacy)

        # Grant permitting project + assignee + reference without title: a project-linked task never presents the
        # project name as if it were the task's own subject.
        catalogue.grants["assignments"]["details"] = ["project", "assignee", "reference"]
        catalogue.publish()
        shown_project_fallback = [
            ev
            for ev in catalogue.shown("assignments")
            if ev["start"] in ({"date": "2026-04-06"}, {"date": "2026-04-10"})
        ]
        assert shown_project_fallback == snapshot(name="project fallback without title")

        # Further restricted grant (assignee only): same-day collisions get deterministic ordinals, no raw ToDo IDs.
        catalogue.grants["assignments"]["details"] = ["assignee"]
        catalogue.publish()
        same_day = [ev["summary"] for ev in catalogue.shown("assignments") if ev["start"] == {"date": "2026-04-11"}]
        assert same_day == ["Assignment (#1) — Noor", "Assignment (#2) — Noor"]
        assert "todo-so-1" not in json.dumps(catalogue.events("assignments"))

        # Restore full grant, then verify subject rename, reassignment, rescheduling, repeat idempotency, and preservation.
        catalogue.grants["assignments"]["details"] = ["title", "party", "project", "assignee", "reference"]
        catalogue.publish()
        catalogue.record("Task", "TASK-1").update(subject="Commission solar inverter")
        catalogue.record("ToDo", "todo-lead-1").update(allocated_to="sam@harbour.invalid", date="2026-04-14")
        updated_metrics = catalogue.publish()
        assert (updated_metrics["created"], updated_metrics["updated"], updated_metrics["deleted"]) == (0, 2, 0)
        assert {lkey: str(ev["id"]) for lkey, ev in catalogue.events_by_key("assignments").items()} == before_ids
        updated_summaries = {ev["summary"] for ev in catalogue.shown("assignments")}
        assert "Commission solar inverter — Noor" in updated_summaries
        assert "Lead follow-up: Quay Solar — Sam" in updated_summaries
        assert "Team standup" in updated_summaries
        assert catalogue.publish() == {"created": 0, "updated": 0, "deleted": 0, "unchanged": 12, "errors": 0}

        # Closing and unassigning removes those entries while preserving unrelated calendar entries.
        for name in (
            "todo-task-1",
            "todo-task-2",
            "todo-task-3",
            "todo-task-4",
            "todo-lead-1",
            "todo-lead-2",
            "todo-lead-email",
            "todo-lead-inbox",
            "todo-proj-1",
            "todo-so-1",
            "todo-qtn-email",
        ):
            catalogue.record("ToDo", name).update(status="Closed")
        catalogue.record("ToDo", "todo-so-2").update(allocated_to=None)
        assert catalogue.publish()["deleted"] == 12
        assert [ev["summary"] for ev in catalogue.events("assignments")] == ["Team standup"]


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC5")
def test_appointment_calendar_keeps_local_times_and_leaves_out_absences(
    tmp_path: Path, snapshot: SnapshotAssertion
) -> None:
    sources = {
        "appointments": {
            "kind": MappingKind.EVENT_APPOINTMENT,
            "select": {"event_categories": ["Meeting"], "unlinked": "sole_company"},
            "details": ["title"],
        }
    }
    records: dict[str, list[Row]] = {
        "Event": [
            _event("EV-SINGLE"),
            _event(
                "EV-MONTHLY",
                starts_on="2026-01-31 16:00:00",
                ends_on="2026-01-31 17:00:00",
                repeat_this_event=1,
                repeat_on="Monthly",
                repeat_till="2026-04-30",
            ),
            _event("EV-PRIVATE", event_type="Private"),
            _event("EV-CANCELLED", status="Cancelled"),
            _event("EV-IMPORTED", pulled_from_google_calendar=1),
            _event("EV-SYNCED", sync_with_google_calendar=1),
            _event("EV-AWAY", event_category="Other", all_day=1),
            _event("EV-AWAY-LINKED"),
        ],
        "Event Participants": [
            {
                "name": "part-1",
                "parent": "EV-AWAY-LINKED",
                "parenttype": "Event",
                "reference_doctype": "Employee",
                "reference_docname": "EMP-1",
            }
        ],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        catalogue.publish()
        assert catalogue.shown("appointments") == snapshot
        before = catalogue.ids("appointments")

        catalogue.record("Event", "EV-SINGLE").update(starts_on="2026-03-30 09:30:00", ends_on="2026-03-30 10:30:00")
        metrics = catalogue.publish()
        assert (metrics["updated"], metrics["unchanged"], metrics["created"], metrics["deleted"]) == (1, 4, 0, 0)
        after = catalogue.ids("appointments")
        assert after["2026-03-30T09:30:00+02:00"] == before.pop("2026-03-10T09:30:00+01:00")
        assert before.items() <= after.items()


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC6")
def test_visit_calendar_shows_each_outstanding_visit_and_follows_an_amendment(
    tmp_path: Path, snapshot: SnapshotAssertion
) -> None:
    def _visit(name: str, schedule: str, day: str, status: str = "Pending") -> Row:
        return {
            "name": name,
            "parent": schedule,
            "parenttype": "Maintenance Schedule",
            "scheduled_date": day,
            "completion_status": status,
            "item_name": "Heat pump",
            "sales_person": "Service team",
        }

    schedule: Row = {"name": "MS-1", "company": "Harbour BV", "docstatus": 1, "customer_name": "Quay Works"}
    sources = {"visits": {"kind": MappingKind.MAINTENANCE_VISIT, "details": ["party", "item", "assignee"]}}
    records: dict[str, list[Row]] = {
        "Maintenance Schedule": [schedule],
        "Maintenance Schedule Detail": [
            _visit("v-1", "MS-1", "2026-03-02", "Fully Completed"),
            _visit("v-2", "MS-1", "2026-06-01", "Partially Completed"),
            _visit("v-3", "MS-1", "2026-09-01"),
        ],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        catalogue.publish()
        assert catalogue.shown("visits") == snapshot
        before = catalogue.ids("visits")

        schedule["docstatus"] = 2
        catalogue.records["Maintenance Schedule"].append({**schedule, "name": "MS-1-1", "docstatus": 1})
        catalogue.records["Maintenance Schedule Detail"] += [
            _visit("v-4", "MS-1-1", "2026-06-01"),
            _visit("v-5", "MS-1-1", "2026-10-01"),
        ]
        catalogue.publish()
        after = catalogue.ids("visits")
        assert sorted(after) == ["2026-06-01", "2026-10-01"]
        assert not set(after.values()) & set(before.values())


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC7")
def test_delivery_calendar_shows_goods_still_to_arrive_on_the_confirmed_date(
    tmp_path: Path, snapshot: SnapshotAssertion
) -> None:
    def _item(name: str, order: str, confirmed: str | None, received: int) -> Row:
        return {
            "name": name,
            "parent": order,
            "parenttype": "Purchase Order",
            "expected_delivery_date": confirmed,
            "schedule_date": "2026-03-31",
            "qty": 10,
            "received_qty": received,
            "delivered_by_supplier": 0,
        }

    def _order(name: str) -> Row:
        return {
            "name": name,
            "company": "Harbour BV",
            "docstatus": 1,
            "status": "To Receive and Bill",
            "supplier_name": "Dock Supplies",
        }

    sources = {
        "deliveries": {
            "kind": MappingKind.EXPECTED_DELIVERY,
            "select": {"unconfirmed": "skip"},
            "details": ["party", "reference"],
        }
    }
    records: dict[str, list[Row]] = {
        "Purchase Order": [_order("PO-1"), _order("PO-2")],
        "Purchase Order Item": [
            _item("a-1", "PO-1", "2026-04-01", 10),
            _item("a-2", "PO-1", "2026-04-01", 4),
            _item("a-3", "PO-1", "2026-04-08", 0),
            _item("a-4", "PO-1", "2026-04-15", 10),
            _item("a-5", "PO-1", None, 0),
            _item("b-1", "PO-2", "2026-04-20", 0),
        ],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        catalogue.publish()
        assert catalogue.shown("deliveries") == snapshot
        before = catalogue.ids("deliveries")

        catalogue.record("Purchase Order Item", "a-2").update(received_qty=10)
        catalogue.record("Purchase Order Item", "a-3").update(expected_delivery_date="2026-04-10")
        catalogue.record("Purchase Order", "PO-2").update(status="Closed")
        catalogue.publish()
        assert catalogue.ids("deliveries") == {"2026-04-10": before["2026-04-08"]}


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC8")
def test_receivables_calendar_shows_the_instalments_a_payment_left_open(
    tmp_path: Path, snapshot: SnapshotAssertion
) -> None:
    sources = {
        "receivables": {
            "kind": MappingKind.RECEIVABLE,
            "details": ["party", "reference", "amount"],
            "links": True,
        }
    }
    records: dict[str, list[Row]] = {
        # 300.00 invoiced in three instalments; 150.00 received without naming one.
        "Sales Invoice": [_invoice("SINV-1", party="Quay Works", outstanding=150.0)],
        "Payment Schedule": [
            _instalment("t-1", "SINV-1", "Sales Invoice", 1, "2026-03-31", 100.0),
            _instalment("t-2", "SINV-1", "Sales Invoice", 2, "2026-04-30", 100.0),
            _instalment("t-3", "SINV-1", "Sales Invoice", 3, "2026-05-31", 100.0),
        ],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        assert catalogue.publish()["created"] == 2
        assert catalogue.shown("receivables") == snapshot

        repeated = catalogue.publish()
        assert repeated == {"created": 0, "updated": 0, "deleted": 0, "unchanged": 2, "errors": 0}

        catalogue.record("Sales Invoice", "SINV-1").update(outstanding_amount=0.0, status="Paid")
        assert catalogue.publish()["deleted"] == 2
        assert catalogue.events("receivables") == []


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC9")
def test_payables_calendar_words_held_instalments_as_on_hold(tmp_path: Path, snapshot: SnapshotAssertion) -> None:
    sources = {"payables": {"kind": MappingKind.PAYABLE, "details": ["party", "reference"]}}
    records: dict[str, list[Row]] = {
        "Purchase Invoice": [
            _invoice("PINV-OPEN", party="Dock Supplies", outstanding=80.0),
            _invoice("PINV-HELD", party="Crane Rental", outstanding=60.0, on_hold=1, release_date="2026-06-01"),
            _invoice("PINV-RETURN", party="Dock Supplies", outstanding=20.0, is_return=1),
            _invoice("PINV-PAID", party="Dock Supplies", outstanding=0.0),
        ],
        "Payment Schedule": [
            _instalment("p-1", "PINV-OPEN", "Purchase Invoice", 1, "2026-04-15", 80.0),
            _instalment("p-2", "PINV-HELD", "Purchase Invoice", 1, "2026-04-20", 30.0),
            _instalment("p-3", "PINV-HELD", "Purchase Invoice", 2, "2026-05-20", 30.0),
            _instalment("p-4", "PINV-RETURN", "Purchase Invoice", 1, "2026-04-21", 20.0),
        ],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        catalogue.publish()
        assert catalogue.shown("payables") == snapshot(name="held")
        before = catalogue.ids("payables")

        catalogue.record("Purchase Invoice", "PINV-HELD").update(on_hold=0, release_date=None)
        assert catalogue.publish()["updated"] == 2
        assert catalogue.shown("payables") == snapshot(name="released")
        assert catalogue.ids("payables") == before


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC10")
def test_restricted_entries_reach_only_authorised_readers(tmp_path: Path, snapshot: SnapshotAssertion) -> None:
    sources = {
        "receivables": {"kind": MappingKind.RECEIVABLE, "details": ["party", "amount"]},
        "payables": {"kind": MappingKind.PAYABLE, "details": ["party"]},
    }
    records: dict[str, list[Row]] = {
        "Sales Invoice": [_invoice("SINV-1", party="Quay Works", outstanding=125.0)],
        "Purchase Invoice": [_invoice("PINV-1", party="Dock Supplies", outstanding=75.0)],
    }
    with _catalogue(tmp_path, sources=sources, records=records) as catalogue:
        finance_readers = f"receivables-readers@{catalogue.domain}"
        whole_team = f"team@{catalogue.domain}"
        catalogue.grants["receivables"]["reader_groups"] = [finance_readers]
        calendar = catalogue.google.calendars[f"receivables@{catalogue.domain}"]
        finance_rule = calendar.acls.pop(f"group:{finance_readers}")
        calendar.acls[f"group:{whole_team}"] = {
            "id": f"group:{whole_team}",
            "role": "reader",
            "scope": {"type": "group", "value": whole_team},
        }
        config = json.loads(catalogue.config_file.read_text(encoding="utf-8"))
        destination = config["mappings"][0]["destination"]
        catalogue.configure(
            {"destination": {**destination, "expected_reader_groups": [whole_team]}}, mapping_id="receivables"
        )
        assert catalogue.execute(CommandName.RUN) is ExitCode.CONFIG_ERROR
        assert catalogue.result()["failure_class"] == FailureClass.PERMISSION_ERROR.value
        assert catalogue.events("receivables") == []
        assert len(catalogue.events("payables")) == 1

        del calendar.acls[f"group:{whole_team}"]
        calendar.acls[f"group:{finance_readers}"] = finance_rule
        catalogue.configure({"destination": destination}, mapping_id="receivables")
        catalogue.publish()
        published = catalogue.events("receivables")[0]
        assert catalogue.shown("receivables") == snapshot(name="details permitted")

        catalogue.grants["receivables"]["details"] = ["amount"]
        catalogue.publish()
        assert catalogue.shown("receivables") == snapshot(name="amount fallback")

        catalogue.grants["receivables"]["details"] = []
        catalogue.publish()
        narrowed = catalogue.events("receivables")[0]
        assert narrowed["id"] == published["id"]
        assert catalogue.shown("receivables") == snapshot(name="details withdrawn")
        assert "Quay Works" not in json.dumps(narrowed) and "125.00" not in json.dumps(narrowed)

        del catalogue.grants["receivables"]
        catalogue.record("Purchase Invoice", "PINV-1").update(due_date="2026-05-15")
        assert catalogue.execute(CommandName.RUN) is ExitCode.CONFIG_ERROR
        assert catalogue.result()["status"] == ResultStatus.PARTIAL.value
        assert [event["id"] for event in catalogue.events("receivables")] == [published["id"]]
        assert list(catalogue.ids("payables")) == ["2026-05-15"]


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC11")
def test_incomplete_source_reading_removes_nothing_and_spares_other_mappings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    order: Row = {
        "name": "PO-1",
        "company": "Harbour BV",
        "docstatus": 1,
        "status": "To Receive",
        "supplier_name": "Dock Supplies",
    }

    def _item(name: str, day: str) -> Row:
        return {
            "name": name,
            "parent": "PO-1",
            "parenttype": "Purchase Order",
            "expected_delivery_date": day,
            "qty": 1,
            "received_qty": 0,
            "delivered_by_supplier": 0,
        }

    sources = {
        "deliveries": {"kind": MappingKind.EXPECTED_DELIVERY, "select": {"unconfirmed": "skip"}},
        "projects": {"kind": MappingKind.PROJECT_TIMELINE, "select": {"project_types": ["Installation"]}},
    }
    records: dict[str, list[Row]] = {
        "Purchase Order": [order],
        "Purchase Order Item": [_item("a-1", "2026-04-01"), _item("a-2", "2026-04-02"), _item("a-3", "2026-04-03")],
        "Project": [_project("PROJ-1")],
    }
    with _catalogue(tmp_path, sources=sources, records=records, page_size=1) as catalogue:
        catalogue.publish()
        before = catalogue.ids("deliveries")

        catalogue.record("Purchase Order Item", "a-1").update(received_qty=1)
        catalogue.record("Project", "PROJ-1").update(expected_start_date="2026-04-08")
        catalogue.erp.arrives_mid_scan["deliveries"] = ("Purchase Order Item", _item("a-4", "2026-04-04"))
        capsys.readouterr()
        assert catalogue.execute(CommandName.RUN) is ExitCode.TRANSIENT
        assert catalogue.ids("deliveries") == before
        assert list(catalogue.ids("projects")) == ["2026-04-08"]
        alerts = json.loads(capsys.readouterr().out)["alerts"]
        assert [alert["mapping_id"] for alert in alerts] == ["deliveries"]


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC12")
def test_cleanup_of_one_mapping_leaves_the_rest_of_a_shared_calendar(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sources = {
        "receivables": {"kind": MappingKind.RECEIVABLE},
        "payables": {"kind": MappingKind.PAYABLE},
    }
    records: dict[str, list[Row]] = {
        "Sales Invoice": [_invoice("SINV-1", party="Quay Works", outstanding=125.0, due_date="2026-04-10")],
        "Purchase Invoice": [_invoice("PINV-1", party="Dock Supplies", outstanding=75.0, due_date="2026-04-20")],
    }
    with _catalogue(tmp_path, sources=sources, records=records, shared_calendar="finance") as catalogue:
        catalogue.publish()
        catalogue.google.calendars[f"finance@{catalogue.domain}"].events["by-hand"] = {
            "id": "by-hand",
            "etag": '"by-hand"',
            "status": "confirmed",
            "summary": "Accountant visits",
            "start": {"date": "2026-04-15"},
            "end": {"date": "2026-04-16"},
        }
        entries = catalogue.ids("finance")

        capsys.readouterr()
        assert catalogue.execute(CommandName.CLEANUP, "--mapping", "receivables", "--dry-run") is ExitCode.OK
        preview = capsys.readouterr().out
        assert entries["2026-04-10"] in preview and entries["2026-04-20"] not in preview
        assert catalogue.ids("finance") == entries

        assert catalogue.execute(CommandName.CLEANUP, "--mapping", "receivables") is ExitCode.OK
        del entries["2026-04-10"]
        assert catalogue.ids("finance") == entries


@pytest.mark.functional
@pytest.mark.spec(SPEC_ID, "UC-CC13")
def test_two_companies_run_the_same_release_with_different_catalogues(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], snapshot: SnapshotAssertion
) -> None:
    orchard_sources: dict[str, dict[str, Any]] = {
        "appointments": {
            "kind": MappingKind.EVENT_APPOINTMENT,
            "select": {"event_categories": ["Meeting"], "unlinked": "sole_company"},
            "details": ["title"],
        },
        # Legacy grant without title/party: proves zero implicit disclosure expansion for other companies.
        "assignments": {
            "kind": MappingKind.TODO_ASSIGNMENT,
            "select": {"reference_doctypes": ["Task"]},
            "details": ["assignee", "reference"],
        },
    }
    harbour_sources: dict[str, dict[str, Any]] = {
        "receivables": {"kind": MappingKind.RECEIVABLE, "details": ["party", "reference"]},
        "projects": {
            "kind": MappingKind.PROJECT_TIMELINE,
            "select": {"project_types": ["Installation"]},
            "details": ["title"],
        },
        "assignments": {
            "kind": MappingKind.TODO_ASSIGNMENT,
            "select": {"reference_doctypes": ["Task", "Lead"]},
            "details": ["title", "party", "assignee", "reference"],
        },
    }
    provider = GoogleEmulatorState()
    orchard = _catalogue(
        tmp_path / "orchard",
        key="orchard",
        time_zone="America/New_York",
        sources=orchard_sources,
        records={
            "Employee": [
                {"name": "EMP-O1", "user_id": "alex@orchard.invalid", "company": "Orchard BV", "first_name": "Alex"}
            ],
            "Event": [_event("EV-ORCHARD")],
            "Task": [_task("TASK-O1", company="Orchard BV", subject="Check irrigation valves")],
            "ToDo": [
                _todo("todo-o1", allocated_to="alex@orchard.invalid", reference_type="Task", reference_name="TASK-O1")
            ],
        },
        provider=provider,
    )
    harbour = _catalogue(
        tmp_path / "harbour",
        sources=harbour_sources,
        provider=provider,
        records={
            "Employee": [
                {"name": "EMP-1", "user_id": "noor@harbour.invalid", "company": "Harbour BV", "first_name": "Noor"}
            ],
            "Sales Invoice": [_invoice("SINV-1", party="Quay Works", outstanding=125.0)],
            "Project": [_project("PROJ-1")],
            "Task": [_task("TASK-H1", subject="Mount remaining 8 panels")],
            "Lead": [{"name": "LEAD-H1", "company": "Harbour BV", "company_name": "Quay Solar"}],
            "ToDo": [
                _todo("todo-h1", reference_type="Task", reference_name="TASK-H1", date="2026-04-08"),
                _todo("todo-h2", reference_type="Lead", reference_name="LEAD-H1", date="2026-04-09"),
            ],
        },
    )
    with orchard as first, harbour as second:
        for catalogue in (first, second):
            capsys.readouterr()
            assert catalogue.execute(CommandName.PREVIEW) is ExitCode.OK
            assert capsys.readouterr().out == snapshot(name=f"{catalogue.domain} preview")
            catalogue.publish()
        assert first.shown("appointments") + first.shown("assignments") == snapshot(name="orchard calendar")
        assert second.shown("receivables") + second.shown("projects") + second.shown("assignments") == snapshot(
            name="harbour calendars"
        )
        assert "Check irrigation valves" not in json.dumps(first.shown("assignments"))
