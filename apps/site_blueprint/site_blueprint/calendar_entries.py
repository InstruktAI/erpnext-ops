"""GET-only calendar entries from the business records a company granted to its calendar publisher."""

import re
from calendar import monthrange
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from html.parser import HTMLParser
from urllib.parse import urlsplit

import frappe
from frappe.utils import get_url_to_form, nowdate

from .calendar_source import (
    CONTRACT_VERSION,
    ENTRIES_METHOD,
    PublisherBinding,
    authorize_projection_caller,
    deny,
    paginate_projection,
    reject,
    whitelist,
)

Row = Mapping[str, object]
Entry = dict[str, object]


class EntryKind(StrEnum):
    """Record kinds a company can grant to its calendar publisher."""

    COMPANY_CLOSURE = "company_closure"
    PROJECT_TIMELINE = "project_timeline"
    TASK = "task"
    TODO_ASSIGNMENT = "todo_assignment"
    EVENT_APPOINTMENT = "event_appointment"
    MAINTENANCE_VISIT = "maintenance_visit"
    EXPECTED_DELIVERY = "expected_delivery"
    RECEIVABLE = "receivable"
    PAYABLE = "payable"


class Segment(StrEnum):
    """Meaning of an entry within its kind, beyond the kind's ordinary entry."""

    HALF_DAY = "half_day"
    DEADLINE = "deadline"
    REQUIRED_BY = "required_by"
    ON_HOLD = "on_hold"


class Detail(StrEnum):
    """Details a grant can permit to leave the site."""

    TITLE = "title"
    PARTY = "party"
    PROJECT = "project"
    ITEM = "item"
    ASSIGNEE = "assignee"
    REFERENCE = "reference"
    AMOUNT = "amount"


class TaskPart(StrEnum):
    """Parts of a task a company can select."""

    WORK = "work"
    DEADLINE = "deadline"


class UnlinkedEvents(StrEnum):
    """What a company chooses for events that no record of a company is linked to."""

    EXCLUDE = "exclude"
    SOLE_COMPANY = "sole_company"


class UnconfirmedDelivery(StrEnum):
    """What a company chooses for ordered items without a confirmed delivery date."""

    SKIP = "skip"
    REQUIRED_BY = "required_by"


_GRANT_KEYS = frozenset({"kind", "reader_groups", "select", "details", "links"})
# Every selection key is mandatory, so a company decides each convention instead of inheriting one.
_SELECT_KEYS: Mapping[EntryKind, frozenset[str]] = {
    EntryKind.COMPANY_CLOSURE: frozenset({"holiday_lists", "closed_on"}),
    EntryKind.PROJECT_TIMELINE: frozenset({"project_types"}),
    EntryKind.TASK: frozenset({"task_types", "parts"}),
    EntryKind.TODO_ASSIGNMENT: frozenset({"reference_doctypes"}),
    EntryKind.EVENT_APPOINTMENT: frozenset({"event_categories", "unlinked"}),
    EntryKind.MAINTENANCE_VISIT: frozenset(),
    EntryKind.EXPECTED_DELIVERY: frozenset({"unconfirmed"}),
    EntryKind.RECEIVABLE: frozenset(),
    EntryKind.PAYABLE: frozenset(),
}
_PERMITTED_DETAILS: Mapping[EntryKind, frozenset[Detail]] = {
    EntryKind.COMPANY_CLOSURE: frozenset({Detail.TITLE}),
    EntryKind.PROJECT_TIMELINE: frozenset({Detail.TITLE, Detail.PARTY}),
    EntryKind.TASK: frozenset({Detail.TITLE, Detail.PROJECT, Detail.ASSIGNEE}),
    EntryKind.TODO_ASSIGNMENT: frozenset(
        {Detail.TITLE, Detail.PARTY, Detail.PROJECT, Detail.ASSIGNEE, Detail.REFERENCE}
    ),
    EntryKind.EVENT_APPOINTMENT: frozenset({Detail.TITLE}),
    EntryKind.MAINTENANCE_VISIT: frozenset({Detail.PARTY, Detail.ITEM, Detail.ASSIGNEE}),
    EntryKind.EXPECTED_DELIVERY: frozenset({Detail.PARTY, Detail.REFERENCE}),
    EntryKind.RECEIVABLE: frozenset({Detail.PARTY, Detail.REFERENCE, Detail.AMOUNT}),
    EntryKind.PAYABLE: frozenset({Detail.PARTY, Detail.REFERENCE, Detail.AMOUNT}),
}

# Records with a company of their own. A to-do or event belongs to a company only through one of these.
_COMPANY_RECORDS = frozenset(
    {
        "Delivery Note",
        "Issue",
        "Lead",
        "Maintenance Schedule",
        "Maintenance Visit",
        "Material Request",
        "Opportunity",
        "Project",
        "Purchase Invoice",
        "Purchase Order",
        "Purchase Receipt",
        "Quotation",
        "Sales Invoice",
        "Sales Order",
        "Task",
        "Warranty Claim",
    }
)
_RECORDS_WITH_PROJECT = frozenset(
    {
        "Delivery Note",
        "Issue",
        "Purchase Invoice",
        "Purchase Order",
        "Purchase Receipt",
        "Sales Invoice",
        "Sales Order",
        "Task",
    }
)
# Explicit human-readable fields on linked company records for todo_assignment grants.
# Leads use company_name or genuine personal name parts (never email-derived lead_name/title).
_RECORD_TITLE_FIELD: Mapping[str, str] = {
    "Issue": "subject",
    "Material Request": "title",
    "Task": "subject",
}
_RECORD_PARTY_FIELD: Mapping[str, str] = {
    "Delivery Note": "customer_name",
    "Maintenance Schedule": "customer_name",
    "Maintenance Visit": "customer_name",
    "Purchase Invoice": "supplier_name",
    "Purchase Order": "supplier_name",
    "Purchase Receipt": "supplier_name",
    "Sales Invoice": "customer_name",
    "Sales Order": "customer_name",
    "Warranty Claim": "customer_name",
}
_LEAD_LINK_PARTY_SOURCE: Mapping[str, str] = {
    "Opportunity": "opportunity_from",
    "Quotation": "quotation_to",
}
_LEAD_NAME_FIELDS = ("company_name", "first_name", "middle_name", "last_name", "email_id")
# Every other linked record, an Employee above all, keeps an event off the calendar.
_EVENT_PARTY_RECORDS = frozenset({"Contact", "Customer", "Prospect", "Supplier"})
# Absences recorded without leave tracking use "Other", so it cannot be selected.
_EVENT_CATEGORIES = frozenset({"Event", "Meeting", "Call", "Sent/Received Email"})
_EVENT_DAYS_BACK = 31
_EVENT_DAYS_AHEAD = 366
# Frappe's own calendar integration gives an event without an end this length.
_OPEN_ENDED_EVENT = timedelta(minutes=10)
_MONTHS_PER_REPEAT: Mapping[str, int] = {"Monthly": 1, "Quarterly": 3, "Half Yearly": 6, "Yearly": 12}
_WEEKDAY_FIELDS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

_OPEN_TASK_STATUSES = ("Open", "Working", "Pending Review", "Overdue")
_ENDED_ORDER_STATUSES = frozenset({"Closed", "On Hold", "Completed", "Cancelled", "Delivered"})
_SMALLEST_AMOUNT = 0.005
_MAX_TEXT = 140
_BRACKETED_ADDRESS = re.compile(r"<[^<>]*[^\s<>@]@[^\s<>@][^<>]*>")


@dataclass(frozen=True)
class SourceGrant:
    """One company-authorised source: what is selected, what may be shown, and to whom."""

    kind: EntryKind
    reader_groups: tuple[str, ...]
    select: Mapping[str, object]
    details: frozenset[Detail]
    links: bool

    def names(self, key: str) -> list[str]:
        """Return a selection that must be a non-empty list of names."""
        return _name_list(self.select.get(key), key)

    def choice(self, key: str, allowed: type[StrEnum]) -> str:
        """Return a selection that must be a member of `allowed`."""
        value = self.select.get(key)
        if not isinstance(value, str) or value not in {member.value for member in allowed}:
            deny(f"Calendar source grant needs '{key}' to be one of its defined choices")
        return value


def _name_list(value: object, key: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
        deny(f"Calendar source grant needs '{key}' as a non-empty list of names")
    return sorted({str(v).strip() for v in value})


def _date_list(value: object, key: str) -> set[date]:
    try:
        return {date.fromisoformat(text) for text in _name_list(value, key)}
    except ValueError:
        deny(f"Calendar source grant needs '{key}' as a list of dates")


def _read_grant(binding: PublisherBinding, source: str | None) -> SourceGrant:
    raw = binding.sources.get(source) if source else None
    if not isinstance(raw, Mapping):
        deny("Requested calendar source is not granted to this calendar publisher identity")
    if set(raw) - _GRANT_KEYS:
        deny("Calendar source grant holds an unknown setting")
    try:
        kind = EntryKind(str(raw.get("kind")))
    except ValueError:
        deny("Calendar source grant names an unsupported kind")
    select = raw.get("select", {})
    if not isinstance(select, Mapping) or set(select) != _SELECT_KEYS[kind]:
        needed = ", ".join(sorted(_SELECT_KEYS[kind])) or "none"
        deny(f"Calendar source grant of kind '{kind}' must make exactly these selections: {needed}")
    raw_details = raw.get("details", [])
    if not isinstance(raw_details, list) or not set(raw_details) <= {d.value for d in _PERMITTED_DETAILS[kind]}:
        deny("Calendar source grant permits a detail its kind does not offer")
    links = raw.get("links", False)
    if not isinstance(links, bool):
        deny("Calendar source grant needs 'links' to be true or false")
    return SourceGrant(
        kind=kind,
        reader_groups=tuple(g.lower() for g in _name_list(raw.get("reader_groups"), "reader_groups")),
        select=select,
        details=frozenset(Detail(d) for d in raw_details),
        links=links,
    )


def _rows(doctype: str, fields: list[str], filters: Mapping[str, object]) -> list[Row]:
    raw: object = frappe.get_all(
        doctype, filters=dict(filters), fields=fields, order_by="name asc", limit_page_length=0
    )
    if not isinstance(raw, list) or not all(isinstance(row, Mapping) and row.get("name") for row in raw):
        reject(f"Unexpected {doctype} query result")
    return raw


def _child_rows(doctype: str, parent_doctype: str, parents: Iterable[str], fields: list[str]) -> dict[str, list[Row]]:
    """Return the child rows of `parents`, grouped by parent."""
    grouped: dict[str, list[Row]] = {name: [] for name in parents}
    if grouped:
        filters = {"parenttype": parent_doctype, "parent": ["in", sorted(grouped)]}
        for row in _rows(doctype, ["name", "parent", *fields], filters):
            grouped[_text(row, "parent")].append(row)
    return grouped


def _labels(doctype: str, field: str, names: Iterable[str]) -> dict[str, str]:
    wanted = sorted({name for name in names if name})
    if not wanted:
        return {}
    return {_text(r, "name"): _text(r, field) for r in _rows(doctype, ["name", field], {"name": ["in", wanted]})}


def _text(row: Row, field: str) -> str:
    return str(row.get(field) or "").strip()


def _number(row: Row, field: str) -> float:
    return float(str(row.get(field) or 0))


def _day(row: Row, field: str) -> date | None:
    moment = _moment(row, field)
    return moment.date() if moment else None


def _moment(row: Row, field: str) -> datetime | None:
    value = row.get(field)
    return datetime.fromisoformat(str(value)) if value else None


class _PlainTextParser(HTMLParser):
    """Extract visible text from stored HTML while dropping markup, comments, and script/style bodies."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._ignored_depth = 0

    @property
    def ignoring(self) -> bool:
        return self._ignored_depth > 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style"}:
            self._ignored_depth += 1
        self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self._ignored_depth:
            self._ignored_depth -= 1
        self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            self._parts.append(data)

    def handle_comment(self, data: str) -> None:
        self._parts.append(" ")

    def handle_decl(self, decl: str) -> None:
        self._parts.append(" ")

    def handle_pi(self, data: str) -> None:
        self._parts.append(" ")

    def unknown_decl(self, data: str) -> None:
        self._parts.append(" ")

    def take_text(self) -> str:
        text = "".join(self._parts)
        self._parts.clear()
        return text


def _strip_html(value: str) -> str:
    """Strip HTML markup with stdlib HTMLParser without truncating unclosed literal '<' text on Python 3.14+."""
    parts: list[str] = []
    rest = value
    while rest:
        parser = _PlainTextParser()
        parser.feed(rest)
        parts.append(parser.take_text())
        tail = parser.rawdata
        if not parser.ignoring and tail.startswith("<") and not tail.startswith("<!--"):
            parts.append("<")
            rest = tail[1:]
        else:
            parser.close()
            parts.append(parser.take_text())
            break
    return "".join(parts)


def _clean(value: str) -> str:
    """Reduce stored text to one short plain line."""
    # Second pass strips markup or angle-bracketed addresses revealed by entity decoding without decoding twice.
    plain = _strip_html(_strip_html(value).replace("&", "&amp;"))
    plain = _BRACKETED_ADDRESS.sub(" ", plain)
    return " ".join(plain.split())[:_MAX_TEXT].strip()


def _entry(
    grant: SourceGrant,
    *,
    key: str,
    start: date,
    end: date,
    details: Mapping[Detail, str],
    record: tuple[str, str],
    segment: Segment | None = None,
) -> Entry:
    """Build one entry: inclusive civil days, or two site-local clock times when both are datetimes."""
    permitted = {d.value: _clean(text) for d, text in details.items() if d in grant.details}
    return {
        "entry_key": key,
        "segment": segment.value if segment else None,
        "timed": isinstance(start, datetime),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "details": {name: text for name, text in permitted.items() if text},
        "link_path": urlsplit(str(get_url_to_form(*record))).path if grant.links else None,
    }


def _personnel_projects() -> set[str]:
    """Return projects HRMS made for people joining or leaving; their names carry the person."""
    names: set[str] = set()
    for doctype in ("Employee Onboarding", "Employee Separation"):
        if frappe.db.exists("DocType", doctype):
            names |= {_text(row, "project") for row in _rows(doctype, ["name", "project"], {})}
    return names - {""}


def _closures(grant: SourceGrant, _binding: PublisherBinding) -> list[Entry]:
    lists = grant.names("holiday_lists")
    if {_text(row, "name") for row in _rows("Holiday List", ["name"], {"name": ["in", lists]})} != set(lists):
        reject("A selected holiday list does not exist")
    closed_on = grant.select["closed_on"]
    chosen = None if closed_on == "every_listed_date" else _date_list(closed_on, "closed_on")
    fields = ["holiday_date", "description", "weekly_off", "is_half_day"]
    # One entry per date: yearly lists overlap, and a closed day is closed once.
    entries: dict[date, Entry] = {}
    for name, days in _child_rows("Holiday", "Holiday List", lists, fields).items():
        for row in days:
            day = _day(row, "holiday_date")
            if day is None or row.get("weekly_off") or (chosen is not None and day not in chosen):
                continue
            entries.setdefault(
                day,
                _entry(
                    grant,
                    key=day.isoformat(),
                    start=day,
                    end=day,
                    details={Detail.TITLE: _text(row, "description")},
                    record=("Holiday List", name),
                    segment=Segment.HALF_DAY if row.get("is_half_day") else None,
                ),
            )
    return list(entries.values())


def _project_timelines(grant: SourceGrant, binding: PublisherBinding) -> list[Entry]:
    filters = {
        "company": binding.company,
        "status": "Open",
        "project_type": ["in", grant.names("project_types")],
    }
    fields = ["name", "project_name", "customer", "is_active", "expected_start_date", "expected_end_date"]
    personnel = _personnel_projects()
    projects = [
        row
        for row in _rows("Project", fields, filters)
        if _text(row, "name") not in personnel and row.get("is_active") != "No"
    ]
    customers = _labels("Customer", "customer_name", (_text(row, "customer") for row in projects))
    entries: list[Entry] = []
    for row in projects:
        start, end = _day(row, "expected_start_date"), _day(row, "expected_end_date")
        if start is None or end is None:
            continue
        name = _text(row, "name")
        details = {
            Detail.TITLE: _text(row, "project_name"),
            Detail.PARTY: customers.get(_text(row, "customer"), ""),
        }
        entries.append(_entry(grant, key=name, start=start, end=end, details=details, record=("Project", name)))
    return entries


def _assignee_names(users: Iterable[str], binding: PublisherBinding) -> dict[str, str]:
    """Resolve user logins to approved display names via same-company Employee records only."""
    wanted = sorted({user for user in users if user})
    if not wanted:
        return {}
    names_by_user: dict[str, set[str]] = {}
    staff_filters = {"user_id": ["in", wanted], "company": binding.company}
    for staff in _rows("Employee", ["name", "user_id", binding.display_name_field], staff_filters):
        display = _text(staff, binding.display_name_field)
        if display:
            names_by_user.setdefault(_text(staff, "user_id"), set()).add(display)
    return {user: next(iter(names)) for user, names in names_by_user.items() if len(names) == 1}


def _task_assignees(task_names: Iterable[str], binding: PublisherBinding) -> dict[str, str]:
    """Return sorted distinct approved display names of open ToDo assignees for each task."""
    wanted = sorted({name for name in task_names if name})
    if not wanted:
        return {}
    filters = {"status": "Open", "reference_type": "Task", "reference_name": ["in", wanted]}
    todos = [
        row for row in _rows("ToDo", ["name", "reference_name", "allocated_to"], filters) if _text(row, "allocated_to")
    ]
    names = _assignee_names((_text(row, "allocated_to") for row in todos), binding)
    grouped: dict[str, set[str]] = {}
    for row in todos:
        display = names.get(_text(row, "allocated_to"), "")
        if display:
            grouped.setdefault(_text(row, "reference_name"), set()).add(display)
    return {task: ", ".join(sorted(displays)) for task, displays in grouped.items()}


def _lead_display_name(row: Row) -> str:
    """Return a Lead's recorded company or personal name, never an email address or email-derived placeholder."""
    company = _text(row, "company_name")
    if company:
        return "" if "@" in company else company
    personal = " ".join(
        part for part in (_text(row, "first_name"), _text(row, "middle_name"), _text(row, "last_name")) if part
    )
    if not personal or "@" in personal:
        return ""
    email = _text(row, "email_id")
    if "@" in email and personal.casefold() == email.split("@", 1)[0].strip().casefold():
        return ""
    return personal


def _tasks(grant: SourceGrant, binding: PublisherBinding) -> list[Entry]:
    parts = grant.names("parts")
    if not set(parts) <= {part.value for part in TaskPart}:
        deny("Calendar source grant selects an unknown part of a task")
    filters = {
        "company": binding.company,
        "status": ["in", list(_OPEN_TASK_STATUSES)],
        "type": ["in", grant.names("task_types")],
        "is_group": 0,
        "is_template": 0,
    }
    tasks = _rows("Task", ["name", "subject", "project", "exp_start_date", "exp_end_date"], filters)
    used = sorted({_text(row, "project") for row in tasks} - {""})
    project_filters = {"name": ["in", used], "company": binding.company, "status": "Open"}
    projects = (
        {
            _text(r, "name"): _text(r, "project_name")
            for r in _rows("Project", ["name", "project_name"], project_filters)
        }
        if used
        else {}
    )
    for name in _personnel_projects():
        projects.pop(name, None)
    eligible_tasks = [row for row in tasks if not _text(row, "project") or _text(row, "project") in projects]
    assignees = (
        _task_assignees((_text(row, "name") for row in eligible_tasks), binding)
        if Detail.ASSIGNEE in grant.details
        else {}
    )
    entries: list[Entry] = []
    for row in eligible_tasks:
        name, project = _text(row, "name"), _text(row, "project")
        start, end = _moment(row, "exp_start_date"), _moment(row, "exp_end_date")
        details = {
            Detail.TITLE: _text(row, "subject"),
            Detail.PROJECT: projects.get(project, ""),
            Detail.ASSIGNEE: assignees.get(name, ""),
        }
        record = ("Task", name)
        if TaskPart.WORK in parts and start and end:
            work_start, work_end = _work_span(start, end)
            key = f"{name}:{TaskPart.WORK}"
            entries.append(_entry(grant, key=key, start=work_start, end=work_end, details=details, record=record))
        if TaskPart.DEADLINE in parts and end:
            entries.append(
                _entry(
                    grant,
                    key=f"{name}:{TaskPart.DEADLINE}",
                    start=end.date(),
                    end=end.date(),
                    details=details,
                    record=record,
                    segment=Segment.DEADLINE,
                )
            )
    return entries


def _work_span(start: datetime, end: datetime) -> tuple[date, date]:
    """Return clock times only when both were planned; ERPNext stores a date alone as midnight."""
    if start.time() != time.min and end.time() != time.min and end > start:
        return start, end
    return start.date(), max(start.date(), end.date())


def _own_records(
    doctype: str,
    names: set[str],
    company: str,
    personnel: set[str],
    *,
    extra_fields: Iterable[str] = (),
) -> dict[str, Row]:
    """Return approved rows of `names` belonging to `company` and to no personnel project."""
    with_project = doctype in _RECORDS_WITH_PROJECT
    fields = list(dict.fromkeys(["name", *(["project"] if with_project else []), *extra_fields]))
    rows = _rows(doctype, fields, {"name": ["in", sorted(names)], "company": company})
    return {
        _text(row, "name"): row for row in rows if _text(row, "project" if with_project else "name") not in personnel
    }


def _todo_record_fields(doctype: str, details: frozenset[Detail]) -> tuple[str, ...]:
    """Return the minimal display fields needed on a linked company record for `details`."""
    fields: list[str] = []
    if Detail.TITLE in details and doctype in _RECORD_TITLE_FIELD:
        fields.append(_RECORD_TITLE_FIELD[doctype])
    if Detail.PROJECT in details and doctype == "Project":
        fields.append("project_name")
    if Detail.PARTY in details:
        if doctype == "Lead":
            fields.extend(_LEAD_NAME_FIELDS)
        elif doctype in _LEAD_LINK_PARTY_SOURCE:
            fields.extend((_LEAD_LINK_PARTY_SOURCE[doctype], "party_name", "customer_name"))
        elif doctype in _RECORD_PARTY_FIELD:
            fields.append(_RECORD_PARTY_FIELD[doctype])
    return tuple(fields)


def _todo_assignments(grant: SourceGrant, binding: PublisherBinding) -> list[Entry]:
    doctypes = grant.names("reference_doctypes")
    if not set(doctypes) <= _COMPANY_RECORDS:
        deny("Calendar source grant selects a record type that to-dos cannot be published for")
    filters = {"status": "Open", "reference_type": ["in", doctypes]}
    fields = ["name", "date", "allocated_to", "reference_type", "reference_name"]
    todos = [row for row in _rows("ToDo", fields, filters) if row.get("date") and _text(row, "allocated_to")]
    personnel = _personnel_projects()
    own: dict[str, dict[str, Row]] = {}
    for doctype in {_text(row, "reference_type") for row in todos}:
        names = {_text(row, "reference_name") for row in todos if row.get("reference_type") == doctype}
        own[doctype] = _own_records(
            doctype,
            names,
            binding.company,
            personnel,
            extra_fields=_todo_record_fields(doctype, grant.details),
        )
    todos = [row for row in todos if _text(row, "reference_name") in own[_text(row, "reference_type")]]
    assignees = (
        _assignee_names((_text(row, "allocated_to") for row in todos), binding)
        if Detail.ASSIGNEE in grant.details
        else {}
    )
    linked_projects: dict[str, str] = {}
    if Detail.PROJECT in grant.details:
        project_ids = {
            _text(own[dt][name], "project")
            for dt in ("Task", "Issue")
            for name in own.get(dt, {})
            if _text(own[dt][name], "project")
        }
        if project_ids:
            project_rows = _own_records(
                "Project", project_ids, binding.company, personnel, extra_fields=("project_name",)
            )
            linked_projects = {name: _text(row, "project_name") for name, row in project_rows.items()}
    linked_leads: dict[str, str] = {}
    if Detail.PARTY in grant.details:
        lead_ids = {
            _text(row, "party_name")
            for dt, source_field in _LEAD_LINK_PARTY_SOURCE.items()
            for row in own.get(dt, {}).values()
            if _text(row, source_field) == "Lead" and _text(row, "party_name")
        }
        if lead_ids:
            lead_rows = _own_records("Lead", lead_ids, binding.company, personnel, extra_fields=_LEAD_NAME_FIELDS)
            linked_leads = {name: _lead_display_name(row) for name, row in lead_rows.items()}
    entries: list[Entry] = []
    for row in todos:
        due = _day(row, "date")
        if due is None:
            continue
        ref_type, ref_name = _text(row, "reference_type"), _text(row, "reference_name")
        reference = (ref_type, ref_name)
        target = own[ref_type][ref_name]
        title = _text(target, _RECORD_TITLE_FIELD[ref_type]) if ref_type in _RECORD_TITLE_FIELD else ""
        if ref_type == "Project":
            project = _text(target, "project_name")
        elif ref_type in ("Task", "Issue"):
            project = linked_projects.get(_text(target, "project"), "")
        else:
            project = ""
        if ref_type == "Lead":
            party = _lead_display_name(target)
        elif ref_type in _LEAD_LINK_PARTY_SOURCE:
            source_field = _LEAD_LINK_PARTY_SOURCE[ref_type]
            party = (
                linked_leads.get(_text(target, "party_name"), "")
                if _text(target, source_field) == "Lead"
                else _text(target, "customer_name")
            )
        elif ref_type in _RECORD_PARTY_FIELD:
            party = _text(target, _RECORD_PARTY_FIELD[ref_type])
        else:
            party = ""
        details = {
            Detail.TITLE: title,
            Detail.PROJECT: project,
            Detail.PARTY: party,
            Detail.ASSIGNEE: assignees.get(_text(row, "allocated_to"), ""),
            Detail.REFERENCE: " ".join(reference),
        }
        entries.append(_entry(grant, key=_text(row, "name"), start=due, end=due, details=details, record=reference))
    return entries


def _event_appointments(grant: SourceGrant, binding: PublisherBinding) -> list[Entry]:
    categories = grant.names("event_categories")
    if not set(categories) <= _EVENT_CATEGORIES:
        deny("Calendar source grant selects an event category that cannot be published")
    unlinked_permitted = grant.choice("unlinked", UnlinkedEvents) == UnlinkedEvents.SOLE_COMPANY
    if unlinked_permitted and [_text(row, "name") for row in _rows("Company", ["name"], {})] != [binding.company]:
        deny("Events without a company record can only be published on a site with one company")
    filters = {
        "status": "Open",
        "event_type": "Public",
        "event_category": ["in", categories],
        "pulled_from_google_calendar": 0,
        "sync_with_google_calendar": 0,
    }
    fields = ["name", "subject", "starts_on", "ends_on", "all_day", "reference_doctype", "reference_docname"]
    events = _rows("Event", [*fields, "repeat_this_event", "repeat_on", "repeat_till", *_WEEKDAY_FIELDS], filters)
    participants = _child_rows(
        "Event Participants",
        "Event",
        (_text(row, "name") for row in events),
        ["reference_doctype", "reference_docname"],
    )
    linked = {
        name: {
            (_text(ref, "reference_doctype"), _text(ref, "reference_docname"))
            for ref in [event, *participants[name]]
            if _text(ref, "reference_doctype")
        }
        for event in events
        for name in [_text(event, "name")]
    }
    personnel = _personnel_projects()
    own: dict[str, dict[str, Row]] = {}
    for doctype in _COMPANY_RECORDS & {kind for refs in linked.values() for kind, _ in refs}:
        names = {name for refs in linked.values() for kind, name in refs if kind == doctype}
        own[doctype] = _own_records(doctype, names, binding.company, personnel)
    entries: list[Entry] = []
    for event in events:
        refs = linked[_text(event, "name")]
        company_refs = {(kind, name) for kind, name in refs if kind in _COMPANY_RECORDS}
        if any(kind not in _EVENT_PARTY_RECORDS for kind, _ in refs - company_refs):
            continue
        if any(name not in own[kind] for kind, name in company_refs) or not (company_refs or unlinked_permitted):
            continue
        entries.extend(_event_entries(grant, event))
    return entries


def _event_entries(grant: SourceGrant, event: Row) -> list[Entry]:
    """Return an event, or each repetition of it, inside the published window."""
    name, starts_on, ends_on = _text(event, "name"), _moment(event, "starts_on"), _moment(event, "ends_on")
    if starts_on is None:
        reject("Event has no start")
    today = date.fromisoformat(str(nowdate()))
    first, last = today - timedelta(days=_EVENT_DAYS_BACK), today + timedelta(days=_EVENT_DAYS_AHEAD)
    all_day = bool(event.get("all_day"))
    end = ends_on if ends_on and ends_on > starts_on else starts_on + (timedelta(0) if all_day else _OPEN_ENDED_EVENT)
    days_long = end.date() - starts_on.date()
    if event.get("repeat_this_event"):
        until = _day(event, "repeat_till")
        days = [
            (f"{name}:{day.isoformat()}", day)
            for day in _repetitions(event, starts_on.date(), first, last)
            if until is None or day + days_long <= until
        ]
    else:
        overlaps = starts_on.date() <= last and end.date() >= first
        days = [(name, starts_on.date())] if overlaps else []
    return [
        _entry(
            grant,
            key=key,
            start=day if all_day else datetime.combine(day, starts_on.time()),
            end=day + days_long if all_day else datetime.combine(day + days_long, end.time()),
            details={Detail.TITLE: _text(event, "subject")},
            record=("Event", name),
        )
        for key, day in days
    ]


def _repetitions(event: Row, start: date, first: date, last: date) -> list[date]:
    """Return repeat dates counted from the series start, so they do not depend on the window."""
    repeat_on = _text(event, "repeat_on")
    if repeat_on in _MONTHS_PER_REPEAT:
        step = _MONTHS_PER_REPEAT[repeat_on]
        months = (last.year - start.year) * 12 + last.month - start.month
        days = [_add_months(start, offset) for offset in range(0, months + 1, step)]
        return [day for day in days if first <= day <= last]
    begin = max(start, first)
    days = [begin + timedelta(days=offset) for offset in range((last - begin).days + 1)]
    if repeat_on == "Weekly":
        return [day for day in days if event.get(_WEEKDAY_FIELDS[day.weekday()])]
    if repeat_on == "Daily":
        return days
    reject("Event repeats in an unknown way")


def _add_months(start: date, months: int) -> date:
    year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
    return date(year, month + 1, min(start.day, monthrange(year, month + 1)[1]))


def _maintenance_visits(grant: SourceGrant, binding: PublisherBinding) -> list[Entry]:
    filters = {"company": binding.company, "docstatus": 1}
    schedules = {_text(r, "name"): r for r in _rows("Maintenance Schedule", ["name", "customer_name"], filters)}
    fields = ["scheduled_date", "completion_status", "item_name", "sales_person"]
    visits = _child_rows("Maintenance Schedule Detail", "Maintenance Schedule", schedules, fields)
    entries: list[Entry] = []
    for name, schedule in schedules.items():
        for row in visits[name]:
            day = _day(row, "scheduled_date")
            if day is None or row.get("completion_status") == "Fully Completed":
                continue
            details = {
                Detail.PARTY: _text(schedule, "customer_name"),
                Detail.ITEM: _text(row, "item_name"),
                Detail.ASSIGNEE: _text(row, "sales_person"),
            }
            record = ("Maintenance Schedule", name)
            entries.append(_entry(grant, key=_text(row, "name"), start=day, end=day, details=details, record=record))
    return entries


def _expected_deliveries(grant: SourceGrant, binding: PublisherBinding) -> list[Entry]:
    unconfirmed = grant.choice("unconfirmed", UnconfirmedDelivery)
    filters = {"company": binding.company, "docstatus": 1}
    orders = {
        _text(row, "name"): row
        for row in _rows("Purchase Order", ["name", "supplier_name", "status"], filters)
        if row.get("status") not in _ENDED_ORDER_STATUSES
    }
    fields = ["expected_delivery_date", "schedule_date", "qty", "received_qty", "delivered_by_supplier"]
    items = _child_rows("Purchase Order Item", "Purchase Order", orders, fields)
    entries: list[Entry] = []
    for name, order in orders.items():
        deliveries: dict[tuple[date, Segment | None], list[Row]] = {}
        for row in items[name]:
            confirmed = _day(row, "expected_delivery_date")
            day = confirmed or (_day(row, "schedule_date") if unconfirmed == UnconfirmedDelivery.REQUIRED_BY else None)
            if day is not None and not row.get("delivered_by_supplier"):
                deliveries.setdefault((day, None if confirmed else Segment.REQUIRED_BY), []).append(row)
        for (day, segment), rows in deliveries.items():
            if all(_number(row, "received_qty") >= _number(row, "qty") for row in rows):
                continue
            entries.append(
                _entry(
                    grant,
                    # Received rows stay in the group, so a part delivery does not change its identity.
                    key=min(_text(row, "name") for row in rows),
                    start=day,
                    end=day,
                    details={Detail.PARTY: _text(order, "supplier_name"), Detail.REFERENCE: name},
                    record=("Purchase Order", name),
                    segment=segment,
                )
            )
    return entries


def _receivables(grant: SourceGrant, binding: PublisherBinding) -> list[Entry]:
    return _instalments(grant, binding, doctype="Sales Invoice", party_field="customer_name", extra_fields=[])


def _payables(grant: SourceGrant, binding: PublisherBinding) -> list[Entry]:
    return _instalments(
        grant,
        binding,
        doctype="Purchase Invoice",
        party_field="supplier_name",
        extra_fields=["on_hold", "release_date"],
    )


def _instalments(
    grant: SourceGrant,
    binding: PublisherBinding,
    *,
    doctype: str,
    party_field: str,
    extra_fields: list[str],
) -> list[Entry]:
    fields = [
        "name",
        party_field,
        "status",
        "due_date",
        "outstanding_amount",
        "currency",
        "party_account_currency",
        "conversion_rate",
        *extra_fields,
    ]
    filters = {"company": binding.company, "docstatus": 1, "is_return": 0, "outstanding_amount": [">", 0]}
    invoices = {
        _text(row, "name"): row for row in _rows(doctype, fields, filters) if row.get("status") != "Internal Transfer"
    }
    schedules = _child_rows("Payment Schedule", doctype, invoices, ["idx", "due_date", "outstanding"])
    today = date.fromisoformat(str(nowdate()))
    entries: list[Entry] = []
    for name, invoice in invoices.items():
        release = _day(invoice, "release_date")
        held = bool(invoice.get("on_hold")) and (release is None or release > today)
        for key, due, amount in _open_instalments(invoice, schedules[name]):
            details = {
                Detail.PARTY: _text(invoice, party_field),
                Detail.REFERENCE: name,
                Detail.AMOUNT: f"{amount:.2f} {_text(invoice, 'currency')}",
            }
            entries.append(
                _entry(
                    grant,
                    key=key,
                    start=due,
                    end=due,
                    details=details,
                    record=(doctype, name),
                    segment=Segment.ON_HOLD if held else None,
                )
            )
    return entries


def _open_instalments(invoice: Row, schedule: list[Row]) -> list[tuple[str, date, float]]:
    """Return (key, due date, open amount) in invoice currency for each unsettled instalment.

    A payment lowers an instalment only when it names the payment term; every other settlement
    lowers the invoice alone. As in ERPNext's dunning, that part settles the oldest instalments first.
    """
    open_total = _number(invoice, "outstanding_amount")
    if _text(invoice, "party_account_currency") != _text(invoice, "currency"):
        open_total /= _number(invoice, "conversion_rate")
    due_dates = {_text(row, "name"): _day(row, "due_date") for row in schedule}
    if not schedule:  # Point-of-sale and opening invoices carry no schedule.
        due_dates = {_text(invoice, "name"): _day(invoice, "due_date")}
    ordered = sorted(schedule, key=lambda row: (str(row.get("due_date")), _number(row, "idx")))
    balances = {_text(row, "name"): _number(row, "outstanding") for row in ordered} or {
        _text(invoice, "name"): open_total
    }
    unassigned = max(sum(balances.values()) - open_total, 0.0)
    result: list[tuple[str, date, float]] = []
    for key, balance in balances.items():
        settled = min(balance, unassigned)
        unassigned -= settled
        due = due_dates[key]
        if balance - settled < _SMALLEST_AMOUNT:
            continue
        if due is None:
            reject("Open invoice has an instalment without a due date")
        result.append((key, due, balance - settled))
    return result


_COLLECTORS: Mapping[EntryKind, Callable[[SourceGrant, PublisherBinding], list[Entry]]] = {
    EntryKind.COMPANY_CLOSURE: _closures,
    EntryKind.PROJECT_TIMELINE: _project_timelines,
    EntryKind.TASK: _tasks,
    EntryKind.TODO_ASSIGNMENT: _todo_assignments,
    EntryKind.EVENT_APPOINTMENT: _event_appointments,
    EntryKind.MAINTENANCE_VISIT: _maintenance_visits,
    EntryKind.EXPECTED_DELIVERY: _expected_deliveries,
    EntryKind.RECEIVABLE: _receivables,
    EntryKind.PAYABLE: _payables,
}


@whitelist(methods=["GET"])
def list_calendar_entries(
    source: str | None = None,
    company: str | None = None,
    after_name: str | None = None,
    page_size: int | str | None = None,
    expected_generation: str | None = None,
) -> dict[str, object]:
    """Return a generation-bound keyset page of the entries of one granted source."""
    binding = authorize_projection_caller(ENTRIES_METHOD, company=company)
    grant = _read_grant(binding, source)
    # Frappe falls back to a fixed foreign timezone when none is set, which would move every clock time.
    time_zone = str(frappe.db.get_single_value("System Settings", "time_zone") or "").strip()
    if not time_zone:
        reject("The site has no timezone set")
    policy: dict[str, object] = {
        "kind": grant.kind.value,
        "reader_groups": list(grant.reader_groups),
        "time_zone": time_zone,
    }
    return {
        "contract_version": CONTRACT_VERSION,
        "site_fqdn": binding.site_fqdn,
        "company": binding.company,
        "authenticated_user": binding.user,
        "source": source,
        **policy,
        **paginate_projection(
            _COLLECTORS[grant.kind](grant, binding),
            key="entry_key",
            policy=policy,
            after_name=after_name,
            page_size=page_size,
            expected_generation=expected_generation,
        ),
    }
