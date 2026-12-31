"""Provider-independent projection, opaque ownership identity, tombstone succession, and planning."""

import base64
import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from datetime import timedelta

from calendar_publisher.models import (
    MANAGED_BY_TAG,
    AbsenceMappingConfig,
    ActionKind,
    CivilSpan,
    ConfigValidationError,
    DesiredOccurrence,
    EntryDetail,
    EntryMappingConfig,
    EntrySegment,
    MappingConfig,
    MappingKind,
    ObservedEvent,
    PlannedAction,
    ProviderUncertaintyError,
    ReconciliationPlan,
    SegmentRole,
    SourceAbsence,
    SourceEntry,
    TimedSpan,
)

PROP_MANAGED_BY = "managed_by"
PROP_TENANT_HASH = "tenant_hash"
PROP_MAPPING_ID = "mapping_id"
PROP_LOGICAL_KEY = "logical_key"
PROP_INCARNATION = "incarnation"
PROP_CONTENT_HASH = "content_hash"
PROP_OWNERSHIP_MAC = "ownership_mac"

_B32HEX_ALPHABET = "0123456789abcdefghijklmnopqrstuv"
_B32_STANDARD = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_TO_B32HEX = str.maketrans(_B32_STANDARD, _B32HEX_ALPHABET)

_SEGMENT_WORDING: Mapping[EntrySegment, str] = {
    EntrySegment.HALF_DAY: "(half day)",
    EntrySegment.DEADLINE: "deadline",
    EntrySegment.REQUIRED_BY: "(required date)",
    EntrySegment.ON_HOLD: "(on hold)",
}
# Title always leads when present. Remaining details keep a stable description order.
_DESCRIBED_DETAILS: Mapping[EntryDetail, str] = {
    EntryDetail.PARTY: "Customer",
    EntryDetail.PROJECT: "Project",
    EntryDetail.ITEM: "Item",
    EntryDetail.ASSIGNEE: "Assigned to",
    EntryDetail.REFERENCE: "Reference",
    EntryDetail.AMOUNT: "Amount",
}
_REFERENCE_DOCTYPES: tuple[str, ...] = (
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
)


def _hmac_hex(key: bytes, payload: str) -> str:
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def tenant_hash(ownership_key: bytes, *, company_key: str, site_fqdn: str, accounting_company: str) -> str:
    """Compute an opaque tenant fingerprint for extendedProperties.private."""
    canonical = json.dumps(
        {
            "accounting_company": accounting_company,
            "company_key": company_key,
            "site_fqdn": site_fqdn.lower(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return _hmac_hex(ownership_key, f"tenant:{canonical}")[:32]


def derive_logical_key(
    ownership_key: bytes,
    *,
    company_key: str,
    site_fqdn: str,
    accounting_company: str,
    mapping_id: str,
    calendar_id: str,
    source_name: str,
    segment_role: SegmentRole,
) -> str:
    """Derive a stable opaque occurrence key independent of dates and display text."""
    canonical = json.dumps(
        {
            "accounting_company": accounting_company,
            "calendar_id": calendar_id,
            "company_key": company_key,
            "mapping_id": mapping_id,
            "segment_role": segment_role.value,
            "site_fqdn": site_fqdn.lower(),
            "source_doctype": "Leave Application",
            "source_name": source_name,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return _hmac_hex(ownership_key, f"occurrence:{canonical}")[:40]


def derive_entry_logical_key(
    ownership_key: bytes,
    *,
    company_key: str,
    site_fqdn: str,
    accounting_company: str,
    mapping: EntryMappingConfig,
    entry_key: str,
) -> str:
    """Derive the stable opaque identity of a granted-source entry, independent of dates and text."""
    canonical = json.dumps(
        {
            "accounting_company": accounting_company,
            "calendar_id": mapping.destination.calendar_id,
            "company_key": company_key,
            "entry_key": entry_key,
            "kind": mapping.kind.value,
            "mapping_id": mapping.mapping_id,
            "site_fqdn": site_fqdn.lower(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return _hmac_hex(ownership_key, f"occurrence:{canonical}")[:40]


def derive_provider_event_id(ownership_key: bytes, *, logical_key: str, incarnation: int = 0) -> str:
    """Derive a deterministic Google Calendar v3 valid base32hex event ID ([a-v0-9])."""
    if incarnation < 0:
        raise ValueError("incarnation must be non-negative")
    digest = hmac.new(ownership_key, f"event-id:{logical_key}:{incarnation}".encode(), hashlib.sha256).digest()
    encoded = base64.b32encode(digest[:20]).decode("ascii").rstrip("=").translate(_TO_B32HEX)
    return f"ecp{encoded}"


def compute_content_hash(*, summary: str, span: CivilSpan | TimedSpan, description: str = "") -> str:
    """Compute a deterministic digest of the sanitized event content.

    The digest is stored on every published event, so an all-day event without a description
    keeps the form it had before clock times and descriptions existed.
    """
    content = {"summary": summary}
    if isinstance(span, CivilSpan):
        content |= {"start_date": span.start.isoformat(), "end_date": span.end_exclusive.isoformat()}
    else:
        content |= {"start": span.start.isoformat(), "end": span.end.isoformat()}
    if description:
        content["description"] = description
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def compute_ownership_mac(
    ownership_key: bytes,
    *,
    calendar_id: str,
    event_id: str,
    tenant_digest: str,
    mapping_id: str,
    logical_key: str,
    incarnation: int,
    content_hash: str,
) -> str:
    """Compute authenticated HMAC binding ownership properties to the exact calendar and event ID."""
    canonical = json.dumps(
        {
            "calendar_id": calendar_id,
            "content_hash": content_hash,
            "event_id": event_id,
            "incarnation": incarnation,
            "logical_key": logical_key,
            "managed_by": MANAGED_BY_TAG,
            "mapping_id": mapping_id,
            "tenant_hash": tenant_digest,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return _hmac_hex(ownership_key, f"ownership:{canonical}")[:32]


def build_ownership_properties(
    ownership_key: bytes,
    *,
    calendar_id: str,
    event_id: str,
    tenant_digest: str,
    mapping_id: str,
    logical_key: str,
    incarnation: int,
    content_hash: str,
) -> dict[str, str]:
    """Construct compact authenticated extendedProperties.private carrying zero raw ERP identifiers."""
    mac = compute_ownership_mac(
        ownership_key,
        calendar_id=calendar_id,
        event_id=event_id,
        tenant_digest=tenant_digest,
        mapping_id=mapping_id,
        logical_key=logical_key,
        incarnation=incarnation,
        content_hash=content_hash,
    )
    return {
        PROP_MANAGED_BY: MANAGED_BY_TAG,
        PROP_TENANT_HASH: tenant_digest,
        PROP_MAPPING_ID: mapping_id,
        PROP_LOGICAL_KEY: logical_key,
        PROP_INCARNATION: str(incarnation),
        PROP_CONTENT_HASH: content_hash,
        PROP_OWNERSHIP_MAC: mac,
    }


def verify_ownership_properties(
    ownership_key: bytes,
    *,
    calendar_id: str,
    event_id: str,
    tenant_digest: str,
    mapping_id: str,
    properties: Mapping[str, str],
) -> tuple[bool, bool, str | None, int | None]:
    """Inspect extendedProperties.private.

    Returns (is_ours, is_uncertain, logical_key, incarnation):
    - (False, False, None, None): unrelated event (not managed by this tenant/mapping)
    - (False, True, None, None): claims our tenant/mapping ownership but fails MAC or format verification
    - (True, False, logical_key, incarnation): verified managed event belonging to this tenant/mapping
    """
    if properties.get(PROP_MANAGED_BY) != MANAGED_BY_TAG:
        return (False, False, None, None)
    if properties.get(PROP_TENANT_HASH) != tenant_digest:
        return (False, False, None, None)
    if properties.get(PROP_MAPPING_ID) != mapping_id:
        return (False, False, None, None)

    logical_key = properties.get(PROP_LOGICAL_KEY, "")
    raw_incarnation = properties.get(PROP_INCARNATION, "")
    content_hash = properties.get(PROP_CONTENT_HASH, "")
    provided_mac = properties.get(PROP_OWNERSHIP_MAC, "")
    if not logical_key or not content_hash or not provided_mac:
        return (False, True, None, None)
    try:
        incarnation = int(raw_incarnation)
    except ValueError:
        return (False, True, None, None)
    if incarnation < 0:
        return (False, True, None, None)

    expected_mac = compute_ownership_mac(
        ownership_key,
        calendar_id=calendar_id,
        event_id=event_id,
        tenant_digest=tenant_digest,
        mapping_id=mapping_id,
        logical_key=logical_key,
        incarnation=incarnation,
        content_hash=content_hash,
    )
    if not hmac.compare_digest(expected_mac, provided_mac):
        return (False, True, None, None)
    return (True, False, logical_key, incarnation)


def project_absence_occurrences(
    absences: Sequence[SourceAbsence],
    *,
    ownership_key: bytes,
    company_key: str,
    site_fqdn: str,
    accounting_company: str,
    mapping: AbsenceMappingConfig,
) -> tuple[DesiredOccurrence, ...]:
    """Project approved absences into sanitized provider-independent civil-date occurrences."""
    desired: list[DesiredOccurrence] = []
    seen_logical_keys: set[str] = set()
    for absence in absences:
        display_name = absence.display_name.strip()
        if not display_name:
            raise ConfigValidationError(
                "approved leave record has blank display name",
                mapping_id=mapping.mapping_id,
            )
        if absence.from_date > absence.to_date:
            raise ConfigValidationError(
                "approved leave record has from_date after to_date",
                mapping_id=mapping.mapping_id,
            )

        segments: list[tuple[SegmentRole, CivilSpan, str]] = []
        day_after = absence.to_date + timedelta(days=1)
        full_summary = f"{display_name} {mapping.away_label.value}"
        partial_summary = f"{display_name} {mapping.partial_day_label.value}"

        if not absence.half_day:
            if absence.half_day_date is not None:
                raise ConfigValidationError(
                    "approved leave record has half_day_date set while half_day is false",
                    mapping_id=mapping.mapping_id,
                )
            segments.append((SegmentRole.FULL, CivilSpan(absence.from_date, day_after), full_summary))
        else:
            half_date = absence.half_day_date
            if half_date is None or half_date < absence.from_date or half_date > absence.to_date:
                raise ConfigValidationError(
                    "approved half-day leave record has missing or out-of-range half_day_date",
                    mapping_id=mapping.mapping_id,
                )
            if absence.from_date < half_date:
                segments.append((SegmentRole.FULL_BEFORE, CivilSpan(absence.from_date, half_date), full_summary))
            after_half = half_date + timedelta(days=1)
            segments.append((SegmentRole.PARTIAL, CivilSpan(half_date, after_half), partial_summary))
            if half_date < absence.to_date:
                segments.append((SegmentRole.FULL_AFTER, CivilSpan(after_half, day_after), full_summary))

        for role, span, summary in segments:
            logical_key = derive_logical_key(
                ownership_key,
                company_key=company_key,
                site_fqdn=site_fqdn,
                accounting_company=accounting_company,
                mapping_id=mapping.mapping_id,
                calendar_id=mapping.destination.calendar_id,
                source_name=absence.source_name,
                segment_role=role,
            )
            if logical_key in seen_logical_keys:
                raise ConfigValidationError(
                    "duplicate logical occurrence identity in source projection",
                    mapping_id=mapping.mapping_id,
                )
            seen_logical_keys.add(logical_key)
            desired.append(
                DesiredOccurrence(
                    logical_key=logical_key,
                    mapping_id=mapping.mapping_id,
                    summary=summary,
                    span=span,
                    content_hash=compute_content_hash(summary=summary, span=span),
                )
            )
    return _in_calendar_order(desired)


def _split_reference(reference: str) -> tuple[str | None, str]:
    """Split a permitted `<DocType> <name>` reference using the closed company-record DocType list."""
    for doctype in _REFERENCE_DOCTYPES:
        prefix = f"{doctype} "
        if reference.startswith(prefix):
            return doctype, reference[len(prefix) :].strip()
    return None, reference


def _with_assignee(base: str, assignee: str) -> str:
    return f"{base} — {assignee}" if assignee else base


def _compose_entry_text(
    entry: SourceEntry,
    mapping: EntryMappingConfig,
    *,
    site_fqdn: str,
) -> tuple[str, str, str, str]:
    """Return `(base_headline, assignee, disambiguator, description)` for one granted-source entry."""
    details = dict(entry.details)
    label = mapping.label.value
    if entry.segment is not None:
        label = f"{label} {_SEGMENT_WORDING[entry.segment]}"
    assignee = ""
    disambiguator = ""

    if mapping.kind is MappingKind.TODO_ASSIGNMENT:
        assignee = details.pop(EntryDetail.ASSIGNEE, "")
        raw_reference = details.get(EntryDetail.REFERENCE, "")
        ref_doctype, ref_id = _split_reference(raw_reference)
        disambiguator = ref_id
        title = details.pop(EntryDetail.TITLE, "")
        if title:
            base = title
        elif project := details.pop(EntryDetail.PROJECT, ""):
            if ref_doctype in (None, "Project"):
                base = f"Project assignment: {project}"
            else:
                base = f"{ref_doctype}: {project}"
        elif party := details.pop(EntryDetail.PARTY, ""):
            if ref_doctype == "Lead":
                base = f"Lead follow-up: {party}"
            elif ref_doctype is not None:
                base = f"{ref_doctype}: {party}"
            else:
                base = f"{label}: {party}"
        elif reference := details.pop(EntryDetail.REFERENCE, ""):
            disambiguator = ""
            if ref_doctype == "Lead" and ref_id:
                base = f"Lead follow-up: {ref_id}"
            elif ref_doctype == "Project" and ref_id:
                base = f"Project assignment: {ref_id}"
            else:
                base = f"{label}: {reference}"
        else:
            base = label
    elif mapping.kind is MappingKind.TASK:
        assignee = details.pop(EntryDetail.ASSIGNEE, "")
        headline = details.pop(EntryDetail.TITLE, "") or details.pop(EntryDetail.PROJECT, "")
        base = f"{label}: {headline}" if headline else label
    elif mapping.kind is MappingKind.MAINTENANCE_VISIT:
        headline = details.pop(EntryDetail.PARTY, "") or details.pop(EntryDetail.ITEM, "")
        if headline:
            base = f"{label}: {headline}"
        else:
            assignee = details.pop(EntryDetail.ASSIGNEE, "")
            base = label
    elif mapping.kind is MappingKind.EXPECTED_DELIVERY:
        headline = details.pop(EntryDetail.PARTY, "") or details.pop(EntryDetail.REFERENCE, "")
        base = f"{label}: {headline}" if headline else label
    elif mapping.kind in {MappingKind.RECEIVABLE, MappingKind.PAYABLE}:
        headline = (
            details.pop(EntryDetail.PARTY, "")
            or details.pop(EntryDetail.REFERENCE, "")
            or details.pop(EntryDetail.AMOUNT, "")
        )
        base = f"{label}: {headline}" if headline else label
    else:
        headline = details.pop(EntryDetail.TITLE, "") or details.pop(EntryDetail.PARTY, "")
        base = f"{label}: {headline}" if headline else label

    lines: list[str] = []
    for key, wording in _DESCRIBED_DETAILS.items():
        value = details.get(key)
        if not value:
            continue
        rendered_wording = (
            "Party" if key is EntryDetail.PARTY and mapping.kind is MappingKind.TODO_ASSIGNMENT else wording
        )
        lines.append(f"{rendered_wording}: {value}")
    if entry.link_path is not None:
        lines.append(f"Open in ERPNext: https://{site_fqdn}{entry.link_path}")
    return base, assignee, disambiguator, "\n".join(lines)


def project_source_entries(
    entries: Sequence[SourceEntry],
    *,
    ownership_key: bytes,
    company_key: str,
    site_fqdn: str,
    accounting_company: str,
    mapping: EntryMappingConfig,
) -> tuple[DesiredOccurrence, ...]:
    """Word the entries of a granted source with the mapping's label and the details the grant permits."""
    staged: list[tuple[SourceEntry, str, str, str, str, str]] = []
    for entry in entries:
        logical_key = derive_entry_logical_key(
            ownership_key,
            company_key=company_key,
            site_fqdn=site_fqdn,
            accounting_company=accounting_company,
            mapping=mapping,
            entry_key=entry.entry_key,
        )
        base, assignee, disambiguator, description = _compose_entry_text(entry, mapping, site_fqdn=site_fqdn)
        staged.append((entry, logical_key, base, assignee, disambiguator, description))

    bases = [item[2] for item in staged]
    summaries = [_with_assignee(item[2], item[3]) for item in staged]

    if mapping.kind is MappingKind.TODO_ASSIGNMENT:
        by_summary: dict[str, list[int]] = {}
        for idx, summary in enumerate(summaries):
            by_summary.setdefault(summary, []).append(idx)
        for indices in by_summary.values():
            if len(indices) < 2:
                continue
            refs = [staged[i][4] for i in indices]
            if len({ref for ref in refs if ref}) > 1:
                for i in indices:
                    ref_id = staged[i][4]
                    if ref_id:
                        bases[i] = f"{bases[i]} ({ref_id})"
                        summaries[i] = _with_assignee(bases[i], staged[i][3])

        by_span_summary: dict[tuple[CivilSpan | TimedSpan, str], list[int]] = {}
        for idx, summary in enumerate(summaries):
            by_span_summary.setdefault((staged[idx][0].span, summary), []).append(idx)
        for indices in by_span_summary.values():
            if len(indices) < 2:
                continue
            ordered = sorted(indices, key=lambda i: staged[i][1])
            for ordinal, i in enumerate(ordered, start=1):
                bases[i] = f"{bases[i]} (#{ordinal})"
                summaries[i] = _with_assignee(bases[i], staged[i][3])

    desired = [
        DesiredOccurrence(
            logical_key=logical_key,
            mapping_id=mapping.mapping_id,
            summary=summaries[idx],
            span=entry.span,
            content_hash=compute_content_hash(summary=summaries[idx], span=entry.span, description=description),
            description=description,
        )
        for idx, (entry, logical_key, _, _, _, description) in enumerate(staged)
    ]
    return _in_calendar_order(desired)


def _in_calendar_order(desired: list[DesiredOccurrence]) -> tuple[DesiredOccurrence, ...]:
    return tuple(sorted(desired, key=lambda item: (item.span.start.isoformat(), item.summary, item.logical_key)))


def event_needs_update(desired: DesiredOccurrence, observed: ObservedEvent) -> bool:
    """Return True if any allowed or forbidden field on observed differs from desired."""
    return not _event_matches_desired(observed, desired)


def _event_matches_desired(observed: ObservedEvent, desired: DesiredOccurrence) -> bool:
    return (
        observed.summary == desired.summary
        and observed.span == desired.span
        and observed.description == desired.description
        and observed.location == ""
        and observed.source_url == ""
        and observed.attachments_count == 0
        and not observed.has_conference_data
        and observed.visibility == "default"
        and observed.transparency == "opaque"
        and observed.recurrence_count == 0
        and observed.attendees_count == 0
        and not observed.use_default_reminders
        and observed.reminder_overrides_count == 0
        and observed.private_properties.get(PROP_CONTENT_HASH) == desired.content_hash
    )


def plan_reconciliation(
    desired_occurrences: Sequence[DesiredOccurrence],
    observed_events: Sequence[ObservedEvent],
    *,
    ownership_key: bytes,
    company_key: str,
    site_fqdn: str,
    accounting_company: str,
    mapping: MappingConfig,
) -> ReconciliationPlan:
    """Compute a deterministic reconciliation plan from complete source and provider inventories."""
    calendar_id = mapping.destination.calendar_id
    t_hash = tenant_hash(
        ownership_key,
        company_key=company_key,
        site_fqdn=site_fqdn,
        accounting_company=accounting_company,
    )

    live_by_logical: dict[str, list[tuple[ObservedEvent, int]]] = {}
    tombstone_ids: set[str] = set()
    tombstone_max_incarnation: dict[str, int] = {}
    unrelated_count = 0

    for event in observed_events:
        if event.status == "cancelled":
            tombstone_ids.add(event.event_id)
            is_ours, _, lkey, inc = verify_ownership_properties(
                ownership_key,
                calendar_id=calendar_id,
                event_id=event.event_id,
                tenant_digest=t_hash,
                mapping_id=mapping.mapping_id,
                properties=event.private_properties,
            )
            if is_ours and lkey is not None and inc is not None:
                prev = tombstone_max_incarnation.get(lkey, -1)
                if inc > prev:
                    tombstone_max_incarnation[lkey] = inc
            continue

        is_ours, is_uncertain, lkey, inc = verify_ownership_properties(
            ownership_key,
            calendar_id=calendar_id,
            event_id=event.event_id,
            tenant_digest=t_hash,
            mapping_id=mapping.mapping_id,
            properties=event.private_properties,
        )
        if is_uncertain:
            raise ProviderUncertaintyError(
                "observed calendar event carries invalid or tampered publisher ownership metadata",
                mapping_id=mapping.mapping_id,
            )
        if not is_ours or lkey is None or inc is None:
            unrelated_count += 1
            continue
        if event.attendees_count > 0:
            raise ProviderUncertaintyError(
                "observed managed calendar event unexpectedly carries attendees; halting affected mapping",
                mapping_id=mapping.mapping_id,
            )
        live_by_logical.setdefault(lkey, []).append((event, inc))

    desired_by_logical = {item.logical_key: item for item in desired_occurrences}
    actions: list[PlannedAction] = []

    for desired in desired_occurrences:
        matches = live_by_logical.pop(desired.logical_key, [])
        if matches:
            matches.sort(key=lambda pair: (pair[1], pair[0].event_id))
            primary_event, primary_inc = matches[0]
            if _event_matches_desired(primary_event, desired):
                actions.append(
                    PlannedAction(
                        kind=ActionKind.UNCHANGED,
                        logical_key=desired.logical_key,
                        event_id=primary_event.event_id,
                        incarnation=primary_inc,
                        desired=desired,
                        observed=primary_event,
                    )
                )
            else:
                actions.append(
                    PlannedAction(
                        kind=ActionKind.UPDATE,
                        logical_key=desired.logical_key,
                        event_id=primary_event.event_id,
                        incarnation=primary_inc,
                        desired=desired,
                        observed=primary_event,
                    )
                )
            for dup_event, dup_inc in matches[1:]:
                if dup_event.event_id == primary_event.event_id:
                    raise ProviderUncertaintyError(
                        "duplicate observation shared event_id with retained occurrence; halting mapping",
                        mapping_id=mapping.mapping_id,
                    )
                actions.append(
                    PlannedAction(
                        kind=ActionKind.DELETE,
                        logical_key=desired.logical_key,
                        event_id=dup_event.event_id,
                        incarnation=dup_inc,
                        observed=dup_event,
                    )
                )
        else:
            start_inc = tombstone_max_incarnation.get(desired.logical_key, -1) + 1
            incarnation = start_inc
            candidate_id = derive_provider_event_id(
                ownership_key,
                logical_key=desired.logical_key,
                incarnation=incarnation,
            )
            while candidate_id in tombstone_ids:
                incarnation += 1
                candidate_id = derive_provider_event_id(
                    ownership_key,
                    logical_key=desired.logical_key,
                    incarnation=incarnation,
                )
            actions.append(
                PlannedAction(
                    kind=ActionKind.CREATE,
                    logical_key=desired.logical_key,
                    event_id=candidate_id,
                    incarnation=incarnation,
                    desired=desired,
                )
            )

    for obsolete_key in sorted(live_by_logical):
        if obsolete_key in desired_by_logical:
            continue
        for obsolete_event, obsolete_inc in sorted(live_by_logical[obsolete_key], key=lambda pair: pair[0].event_id):
            actions.append(
                PlannedAction(
                    kind=ActionKind.DELETE,
                    logical_key=obsolete_key,
                    event_id=obsolete_event.event_id,
                    incarnation=obsolete_inc,
                    observed=obsolete_event,
                )
            )

    return ReconciliationPlan(
        mapping_id=mapping.mapping_id,
        calendar_id=calendar_id,
        audience=mapping.destination.audience,
        actions=tuple(actions),
        unrelated_count=unrelated_count,
    )


def plan_cleanup(
    observed_events: Sequence[ObservedEvent],
    *,
    ownership_key: bytes,
    company_key: str,
    site_fqdn: str,
    accounting_company: str,
    mapping: MappingConfig,
) -> ReconciliationPlan:
    """Plan safe removal of ONLY MAC-verified publisher-owned entries for one mapping."""
    return plan_reconciliation(
        (),
        observed_events,
        ownership_key=ownership_key,
        company_key=company_key,
        site_fqdn=site_fqdn,
        accounting_company=accounting_company,
        mapping=mapping,
    )
