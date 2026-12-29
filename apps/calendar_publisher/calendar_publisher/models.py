"""Typed immutable models, enums, configuration validation, and wire schemas for the calendar publisher."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import IntEnum, StrEnum
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PACKAGE_NAME = "erpnext-calendar-publisher"
PACKAGE_VERSION = "0.3.0"
APP_PACKAGE_SCHEMA_VERSION = 1
CONFIG_SCHEMA_VERSION = 1
STATE_SCHEMA_VERSION = 1
MIN_ROLLBACK_STATE_VERSION = 1
RESULT_SCHEMA_VERSION = 1
SOURCE_CONTRACT_VERSION = "1"
MANAGED_BY_TAG = "erpnext-calendar-publisher"

CREDENTIAL_SLOT_ERP_API_TOKEN = "erp_api_token"
CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT = "google_oauth_grant"
CREDENTIAL_SLOT_OWNERSHIP_KEY = "ownership_key"
SYNTHETIC_LOOPBACK_ENV = "ERPNEXT_CALENDAR_PUBLISHER_SYNTHETIC_LOOPBACK"

APPROVED_DISPLAY_NAME_FIELDS = frozenset({"first_name", "preferred_name", "nickname", "calendar_display_name"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SYNTHETIC_RESERVED_TLDS = (".invalid", ".test")


def is_synthetic_domain(value: str | None) -> bool:
    """Return True only when a host or email explicitly uses an RFC 2606 reserved synthetic TLD (.invalid or .test)."""
    if not value:
        return False
    cleaned = value.strip().lower()
    if "@" in cleaned:
        _, _, domain = cleaned.rpartition("@")
        return domain.endswith(SYNTHETIC_RESERVED_TLDS)
    return cleaned.endswith(SYNTHETIC_RESERVED_TLDS)


_COMPANY_KEY_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_MAPPING_ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_ENTRY_MAPPING_KEYS = frozenset({"mapping_id", "kind", "enabled", "destination", "source", "label"})


class ExitCode(IntEnum):
    """Guest application contract exit codes."""

    OK = 0
    TRANSIENT = 10
    CONFIG_ERROR = 20
    AUTH_ERROR = 30
    STATE_ERROR = 40
    RUNTIME_ERROR = 1


class CommandName(StrEnum):
    """Supported bounded runtime invocation commands."""

    CHECK = "check"
    PREVIEW = "preview"
    RUN = "run"
    MIGRATE = "migrate"
    CLEANUP = "cleanup"
    ROTATE_KEY = "rotate-key"


class ResultStatus(StrEnum):
    """Bounded status values for the guest result file."""

    OK = "ok"
    PARTIAL = "partial"
    FAILED = "failed"


class FailureClass(StrEnum):
    """Bounded redacted failure classes aligned with the guest hosting contract."""

    NONE = "none"
    TRANSIENT = "transient"
    CONFIG_ERROR = "config_error"
    AUTH_ERROR = "auth_error"
    PERMISSION_ERROR = "permission_error"
    STATE_ERROR = "state_error"
    PROVIDER_ERROR = "provider_error"
    RUNTIME_ERROR = "runtime_error"
    TIMEOUT = "timeout"
    INVALID_RESULT = "invalid_result"


class CalendarOwnershipMode(StrEnum):
    """Whether the company created a new secondary calendar or adopted an existing one."""

    OWNED = "owned"
    ADOPTED = "adopted"


class MappingKind(StrEnum):
    """Supported authoritative ERPNext projection mappings."""

    APPROVED_ABSENCE = "approved_absence"
    COMPANY_CLOSURE = "company_closure"
    PROJECT_TIMELINE = "project_timeline"
    TASK = "task"
    TODO_ASSIGNMENT = "todo_assignment"
    EVENT_APPOINTMENT = "event_appointment"
    MAINTENANCE_VISIT = "maintenance_visit"
    EXPECTED_DELIVERY = "expected_delivery"
    RECEIVABLE = "receivable"
    PAYABLE = "payable"


class EntryLabel(StrEnum):
    """Closed allowlist of labels for entries other than absences."""

    CLOSED = "Closed"
    COMPANY_CLOSURE = "Company closure"
    PROJECT = "Project"
    INSTALLATION = "Installation"
    TASK = "Task"
    PLANNED_WORK = "Planned work"
    VISIT = "Visit"
    ASSIGNMENT = "Assignment"
    TO_DO = "To do"
    APPOINTMENT = "Appointment"
    MEETING = "Meeting"
    MAINTENANCE_VISIT = "Maintenance visit"
    SERVICE_VISIT = "Service visit"
    EXPECTED_DELIVERY = "Expected delivery"
    DELIVERY = "Delivery"
    RECEIVABLE_DUE = "Receivable due"
    CUSTOMER_PAYMENT_DUE = "Customer payment due"
    PAYABLE_DUE = "Payable due"
    SUPPLIER_PAYMENT_DUE = "Supplier payment due"


# The first label of a kind is its default.
LABELS_BY_KIND: Mapping[MappingKind, tuple[EntryLabel, ...]] = {
    MappingKind.COMPANY_CLOSURE: (EntryLabel.CLOSED, EntryLabel.COMPANY_CLOSURE),
    MappingKind.PROJECT_TIMELINE: (EntryLabel.PROJECT, EntryLabel.INSTALLATION),
    MappingKind.TASK: (EntryLabel.TASK, EntryLabel.PLANNED_WORK, EntryLabel.INSTALLATION, EntryLabel.VISIT),
    MappingKind.TODO_ASSIGNMENT: (EntryLabel.ASSIGNMENT, EntryLabel.TO_DO),
    MappingKind.EVENT_APPOINTMENT: (EntryLabel.APPOINTMENT, EntryLabel.MEETING, EntryLabel.VISIT),
    MappingKind.MAINTENANCE_VISIT: (EntryLabel.MAINTENANCE_VISIT, EntryLabel.SERVICE_VISIT, EntryLabel.VISIT),
    MappingKind.EXPECTED_DELIVERY: (EntryLabel.EXPECTED_DELIVERY, EntryLabel.DELIVERY),
    MappingKind.RECEIVABLE: (EntryLabel.RECEIVABLE_DUE, EntryLabel.CUSTOMER_PAYMENT_DUE),
    MappingKind.PAYABLE: (EntryLabel.PAYABLE_DUE, EntryLabel.SUPPLIER_PAYMENT_DUE),
}


class EntrySegment(StrEnum):
    """Meaning of an entry within its kind, beyond the kind's ordinary entry."""

    HALF_DAY = "half_day"
    DEADLINE = "deadline"
    REQUIRED_BY = "required_by"
    ON_HOLD = "on_hold"


class EntryDetail(StrEnum):
    """Details the site can permit, in the order an entry shows them."""

    TITLE = "title"
    PARTY = "party"
    PROJECT = "project"
    ITEM = "item"
    ASSIGNEE = "assignee"
    REFERENCE = "reference"
    AMOUNT = "amount"
    CREW = "crew"
    WORK_SITE = "work_site"


class AwayLabel(StrEnum):
    """Closed allowlist of generic full-day absence labels."""

    AWAY = "away"
    OUT_OF_OFFICE = "out of office"
    NOT_AVAILABLE = "not available"


class PartialDayLabel(StrEnum):
    """Closed allowlist of unambiguous generic partial-day absence labels without clock hours."""

    HALF_DAY = "away (half day)"
    PARTIAL_DAY_OFF = "partial day off"
    OUT_OF_OFFICE_HALF_DAY = "out of office (half day)"


class GoogleEndpointRole(StrEnum):
    """Strict per-endpoint Google origin binding."""

    CALENDAR_API = "calendar_api"
    OAUTH_TOKEN = "oauth_token"
    OAUTH_REVOKE = "oauth_revoke"
    OAUTH_AUTH = "oauth_auth"
    OIDC_USERINFO = "oidc_userinfo"


GOOGLE_ENDPOINT_HOSTS: Mapping[GoogleEndpointRole, str] = {
    GoogleEndpointRole.CALENDAR_API: "www.googleapis.com",
    GoogleEndpointRole.OAUTH_TOKEN: "oauth2.googleapis.com",
    GoogleEndpointRole.OAUTH_REVOKE: "oauth2.googleapis.com",
    GoogleEndpointRole.OAUTH_AUTH: "accounts.google.com",
    GoogleEndpointRole.OIDC_USERINFO: "openidconnect.googleapis.com",
}


class SegmentRole(StrEnum):
    """Deterministic occurrence segment roles for inclusive and partial-day absences."""

    FULL = "full"
    FULL_BEFORE = "full_before"
    PARTIAL = "partial"
    FULL_AFTER = "full_after"


class ActionKind(StrEnum):
    """Planned reconciliation mutation actions."""

    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    UNCHANGED = "unchanged"


class AuthHealth(StrEnum):
    """Redacted provider authorization health standing."""

    HEALTHY = "healthy"
    REFRESHED = "refreshed"
    REVOKED = "revoked"
    UNKNOWN = "unknown"


class PublisherError(Exception):
    """Base typed error carrying redacted failure classification and exit code."""

    def __init__(
        self,
        message: str,
        *,
        failure_class: FailureClass,
        exit_code: ExitCode,
        retryable: bool = False,
        mapping_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_class = failure_class
        self.exit_code = exit_code
        self.retryable = retryable
        self.mapping_id = mapping_id


class ConfigValidationError(PublisherError):
    """Raised when configuration or policy invariants fail."""

    def __init__(self, message: str, *, mapping_id: str | None = None) -> None:
        super().__init__(
            message,
            failure_class=FailureClass.CONFIG_ERROR,
            exit_code=ExitCode.CONFIG_ERROR,
            retryable=False,
            mapping_id=mapping_id,
        )


class PermissionCheckError(PublisherError):
    """Raised when source or provider permission, ownership, or ACL checks fail closed."""

    def __init__(self, message: str, *, mapping_id: str | None = None) -> None:
        super().__init__(
            message,
            failure_class=FailureClass.PERMISSION_ERROR,
            exit_code=ExitCode.CONFIG_ERROR,
            retryable=False,
            mapping_id=mapping_id,
        )


class AuthorizationError(PublisherError):
    """Raised when source or provider credentials are invalid or revoked."""

    def __init__(self, message: str, *, mapping_id: str | None = None) -> None:
        super().__init__(
            message,
            failure_class=FailureClass.AUTH_ERROR,
            exit_code=ExitCode.AUTH_ERROR,
            retryable=False,
            mapping_id=mapping_id,
        )


class StateCompatibilityError(PublisherError):
    """Raised when durable state is corrupt or incompatible with this release."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            failure_class=FailureClass.STATE_ERROR,
            exit_code=ExitCode.STATE_ERROR,
            retryable=False,
        )


class TransientOperationError(PublisherError):
    """Raised on retryable outages, incomplete scans, quota limits, or lock contention."""

    def __init__(self, message: str, *, mapping_id: str | None = None) -> None:
        super().__init__(
            message,
            failure_class=FailureClass.TRANSIENT,
            exit_code=ExitCode.TRANSIENT,
            retryable=True,
            mapping_id=mapping_id,
        )


class ProviderUncertaintyError(PublisherError):
    """Raised when provider ownership, participants, or conflict state is uncertain."""

    def __init__(self, message: str, *, mapping_id: str | None = None) -> None:
        super().__init__(
            message,
            failure_class=FailureClass.PROVIDER_ERROR,
            exit_code=ExitCode.CONFIG_ERROR,
            retryable=False,
            mapping_id=mapping_id,
        )


class SourceUnavailableError(TransientOperationError):
    """Raised when the ERPNext site itself cannot be read, which concerns every mapping."""


@dataclass(frozen=True)
class CalendarDestination:
    """Audience-controlled external calendar destination binding."""

    calendar_id: str
    audience: str
    ownership_mode: CalendarOwnershipMode
    expected_data_owner: str
    expected_reader_groups: tuple[str, ...]
    expected_writer_accounts: tuple[str, ...]
    allowed_owner_accounts: tuple[str, ...] = ()


@dataclass(frozen=True)
class AbsenceMappingConfig:
    """Configuration for one approved-absence calendar projection mapping (disabled by default)."""

    mapping_id: str
    kind: MappingKind
    enabled: bool
    destination: CalendarDestination
    away_label: AwayLabel = AwayLabel.AWAY
    partial_day_label: PartialDayLabel = PartialDayLabel.HALF_DAY


@dataclass(frozen=True)
class EntryMappingConfig:
    """Configuration for one mapping that publishes a source granted on the company's site."""

    mapping_id: str
    kind: MappingKind
    enabled: bool
    destination: CalendarDestination
    source: str
    label: EntryLabel


MappingConfig = AbsenceMappingConfig | EntryMappingConfig


@dataclass(frozen=True)
class PublisherConfig:
    """Validated company-scoped publisher configuration."""

    schema_version: int
    company_key: str
    site_fqdn: str
    erpnext_base_url: str
    accounting_company: str
    expected_source_user: str
    expected_display_name_field: str
    timezone: str
    google_api_base_url: str
    google_oauth_token_url: str
    google_oauth_revoke_url: str
    expected_google_account: str
    mappings: tuple[MappingConfig, ...]
    page_size: int = 100
    request_timeout_seconds: float = 15.0
    max_retries: int = 3
    ca_cert_path: str | None = None
    allow_synthetic_loopback: bool = False


@dataclass(frozen=True)
class SourceAbsence:
    """Minimized submitted approved leave record returned by the ERPNext source boundary."""

    source_name: str
    employee_id: str
    display_name: str
    from_date: date
    to_date: date
    half_day: bool
    half_day_date: date | None


@dataclass(frozen=True)
class CivilSpan:
    """Whole civil days, the same dates in every timezone."""

    start: date
    end_exclusive: date


@dataclass(frozen=True)
class TimedSpan:
    """Two instants, held in UTC so that equal instants compare equal."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", self.start.astimezone(UTC))
        object.__setattr__(self, "end", self.end.astimezone(UTC))


@dataclass(frozen=True)
class SourceEntry:
    """One entry of a granted source; `span` is civil or already placed in the site's timezone."""

    entry_key: str
    segment: EntrySegment | None
    span: CivilSpan | TimedSpan
    details: Mapping[EntryDetail, str]
    link_path: str | None


@dataclass(frozen=True)
class DesiredOccurrence:
    """Provider-independent desired calendar occurrence."""

    logical_key: str
    mapping_id: str
    summary: str
    span: CivilSpan | TimedSpan
    content_hash: str
    description: str = ""


@dataclass(frozen=True)
class ObservedEvent:
    """Observed Google Calendar v3 event from a complete paginated inventory."""

    event_id: str
    etag: str
    status: str
    summary: str
    span: CivilSpan | TimedSpan | None
    description: str
    attendees_count: int
    use_default_reminders: bool
    reminder_overrides_count: int
    private_properties: Mapping[str, str]
    location: str = ""
    source_url: str = ""
    attachments_count: int = 0
    has_conference_data: bool = False
    visibility: str = "default"
    transparency: str = "opaque"
    recurrence_count: int = 0


@dataclass(frozen=True)
class PlannedAction:
    """Single reconciliation action produced by the pure planner."""

    kind: ActionKind
    logical_key: str
    event_id: str
    incarnation: int
    desired: DesiredOccurrence | None = None
    observed: ObservedEvent | None = None


@dataclass(frozen=True)
class ReconciliationPlan:
    """Complete reconciliation plan for one mapping and destination calendar."""

    mapping_id: str
    calendar_id: str
    audience: str
    actions: tuple[PlannedAction, ...]
    unrelated_count: int


@dataclass(frozen=True)
class RunMetrics:
    """Redacted operation counts for one bounded invocation."""

    created: int = 0
    updated: int = 0
    deleted: int = 0
    unchanged: int = 0
    errors: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "created": self.created,
            "updated": self.updated,
            "deleted": self.deleted,
            "unchanged": self.unchanged,
            "errors": self.errors,
        }


@dataclass(frozen=True)
class ApiCallCounts:
    """Per-caller external API call counts for quota accounting."""

    source: int = 0
    idp: int = 0
    calendar: int = 0
    admin: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "admin": self.admin,
            "calendar": self.calendar,
            "oauth": self.idp,
            "source": self.source,
        }

    def to_logfmt(self) -> str:
        return f"api_calls source={self.source} oauth={self.idp} calendar={self.calendar} admin={self.admin}"


@dataclass(frozen=True)
class RedactedAlert:
    """Redacted operator alert payload containing zero business or credential values."""

    episode_key: str
    failure_class: FailureClass
    company_key: str
    mapping_id: str
    freshness: str
    retryable: bool
    recovery_action: str

    def to_dict(self) -> dict[str, object]:
        return {
            "episode_key": self.episode_key,
            "failure_class": self.failure_class.value,
            "company_key": self.company_key,
            "mapping_id": self.mapping_id,
            "freshness": self.freshness,
            "retryable": self.retryable,
            "recovery_action": self.recovery_action,
        }


@dataclass(frozen=True)
class PublisherState:
    """Minimal earned durable state: schema compatibility plus unresolved retirement cleanup mappings only."""

    schema_version: int = STATE_SCHEMA_VERSION
    unresolved_cleanup: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "unresolved_cleanup": list(self.unresolved_cleanup),
        }


@dataclass(frozen=True)
class BoundedResult:
    """Bounded structured result written to INSTRUKT_APP_RESULT_FILE before exit."""

    status: ResultStatus
    failure_class: FailureClass
    retryable: bool
    state_dirty: bool
    metrics: RunMetrics
    schema_version: int = RESULT_SCHEMA_VERSION
    state_schema_version: int = STATE_SCHEMA_VERSION

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "status": self.status.value,
            "failure_class": self.failure_class.value,
            "retryable": self.retryable,
            "state_schema_version": self.state_schema_version,
            "state_dirty": self.state_dirty,
            "metrics": self.metrics.to_dict(),
        }


@dataclass(frozen=True)
class CommandOutcome:
    """Complete result returned by an engine command execution."""

    exit_code: ExitCode
    result: BoundedResult
    preview_lines: tuple[str, ...] = ()
    alerts: tuple[RedactedAlert, ...] = ()
    auth_health: AuthHealth = AuthHealth.UNKNOWN
    api_calls: ApiCallCounts = field(default_factory=ApiCallCounts)
    alert_delivery_errors: int = 0
    detail: str = ""

    def to_cli_summary(self) -> dict[str, object]:
        """Redacted operator CLI summary surfacing per-mapping alerts, delivery status, and per-caller API counts."""
        return {
            "alert_delivery_errors": self.alert_delivery_errors,
            "alerts": [alert.to_dict() for alert in self.alerts],
            "api_calls": self.api_calls.to_dict(),
            "auth_health": self.auth_health.value,
            "result": self.result.to_dict(),
        }


def _require_str(raw: Mapping[str, object], key: str, *, context: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigValidationError(f"{context}: '{key}' must be a non-empty string")
    return value.strip()


def _require_str_list(
    raw: Mapping[str, object], key: str, *, context: str, allow_empty: bool = False
) -> tuple[str, ...]:
    value = raw.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ConfigValidationError(f"{context}: '{key}' must be a list of non-empty strings")
    result = tuple(item.strip() for item in value)
    if not allow_empty and not result:
        raise ConfigValidationError(f"{context}: '{key}' must not be empty")
    return result


def validate_erp_origin(
    raw_url: str,
    *,
    expected_site_fqdn: str,
    allow_synthetic_loopback: bool = False,
) -> str:
    """Restrict ERPNext credential-bearing URL to the bound HTTPS site FQDN.

    Loopback HTTP is rejected in production and permitted only when explicitly opted into for
    RFC 2606 reserved synthetic (`.invalid` or `.test`) domains.
    """
    parsed = urlsplit(raw_url.strip())
    host = (parsed.hostname or "").lower()
    if not host or parsed.scheme not in {"https", "http"}:
        raise ConfigValidationError("erpnext_base_url must be a valid HTTP(S) URL")
    if host in LOOPBACK_HOSTS:
        if not allow_synthetic_loopback or not is_synthetic_domain(expected_site_fqdn):
            raise ConfigValidationError(
                "loopback HTTP erpnext_base_url is forbidden outside explicit synthetic .invalid/.test runs"
            )
        return raw_url.strip().rstrip("/")
    if parsed.scheme != "https":
        raise ConfigValidationError("erpnext_base_url must use HTTPS")
    if host != expected_site_fqdn.lower():
        raise ConfigValidationError("erpnext_base_url host must match configured site_fqdn")
    return raw_url.strip().rstrip("/")


def validate_google_origin(
    raw_url: str,
    *,
    role: GoogleEndpointRole,
    label: str,
    allow_synthetic_loopback: bool = False,
) -> str:
    """Restrict each Google credential-bearing URL to its exact endpoint HTTPS host.

    Loopback HTTP is rejected in production and permitted only when explicitly opted into for
    synthetic tests.
    """
    parsed = urlsplit(raw_url.strip())
    host = (parsed.hostname or "").lower()
    if not host or parsed.scheme not in {"https", "http"}:
        raise ConfigValidationError(f"{label} must be a valid HTTP(S) URL")
    if host in LOOPBACK_HOSTS:
        if not allow_synthetic_loopback:
            raise ConfigValidationError(f"loopback HTTP {label} is forbidden outside explicit synthetic test runs")
        return raw_url.strip().rstrip("/")
    expected_host = GOOGLE_ENDPOINT_HOSTS[role]
    if parsed.scheme != "https" or host != expected_host:
        raise ConfigValidationError(f"{label} must target HTTPS origin '{expected_host}'")
    return raw_url.strip().rstrip("/")


def _parse_label[L: StrEnum](entry: Mapping[str, object], key: str, default: L, *, ctx: str) -> L:
    raw = str(entry.get(key, default.value)).strip()
    try:
        return type(default)(raw)
    except ValueError as exc:
        raise ConfigValidationError(f"{ctx}: unsupported {key} '{raw}'") from exc


def _parse_destination(raw_dest: object, *, ctx: str) -> CalendarDestination:
    if not isinstance(raw_dest, Mapping):
        raise ConfigValidationError(f"{ctx} must be an object")
    raw_mode = _require_str(raw_dest, "ownership_mode", context=ctx)
    try:
        ownership_mode = CalendarOwnershipMode(raw_mode)
    except ValueError as exc:
        raise ConfigValidationError(f"{ctx}: invalid ownership_mode '{raw_mode}'") from exc

    def _accounts(key: str, *, allow_empty: bool = False) -> tuple[str, ...]:
        return tuple(a.lower() for a in _require_str_list(raw_dest, key, context=ctx, allow_empty=allow_empty))

    return CalendarDestination(
        calendar_id=_require_str(raw_dest, "calendar_id", context=ctx),
        audience=_require_str(raw_dest, "audience", context=ctx),
        ownership_mode=ownership_mode,
        expected_data_owner=_require_str(raw_dest, "expected_data_owner", context=ctx).lower(),
        expected_reader_groups=_accounts("expected_reader_groups"),
        expected_writer_accounts=_accounts("expected_writer_accounts"),
        allowed_owner_accounts=(
            _accounts("allowed_owner_accounts", allow_empty=True) if "allowed_owner_accounts" in raw_dest else ()
        ),
    )


def _parse_mapping(entry: Mapping[str, object], *, ctx: str) -> MappingConfig:
    if "full_day_template" in entry or "partial_day_template" in entry:
        raise ConfigValidationError(
            f"{ctx}: free-text summary templates are forbidden; use allowlisted 'away_label' and 'partial_day_label'"
        )
    mapping_id = _require_str(entry, "mapping_id", context=ctx)
    if not _MAPPING_ID_RE.match(mapping_id):
        raise ConfigValidationError(f"{ctx}: invalid mapping_id '{mapping_id}'")
    raw_kind = _require_str(entry, "kind", context=ctx)
    try:
        kind = MappingKind(raw_kind)
    except ValueError as exc:
        raise ConfigValidationError(f"{ctx}: unsupported mapping kind '{raw_kind}'") from exc
    enabled = entry.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigValidationError(f"{ctx}: 'enabled' must be a boolean")
    destination = _parse_destination(entry.get("destination"), ctx=f"{ctx}.destination")
    if kind is MappingKind.APPROVED_ABSENCE:
        return AbsenceMappingConfig(
            mapping_id=mapping_id,
            kind=kind,
            enabled=enabled,
            destination=destination,
            away_label=_parse_label(entry, "away_label", AwayLabel.AWAY, ctx=ctx),
            partial_day_label=_parse_label(entry, "partial_day_label", PartialDayLabel.HALF_DAY, ctx=ctx),
        )
    unknown = set(entry) - _ENTRY_MAPPING_KEYS
    if unknown:
        raise ConfigValidationError(
            f"{ctx}: unsupported setting(s) {', '.join(sorted(unknown))}; "
            "selected records, details and links are granted on the company's site"
        )
    label = _parse_label(entry, "label", LABELS_BY_KIND[kind][0], ctx=ctx)
    if label not in LABELS_BY_KIND[kind]:
        raise ConfigValidationError(f"{ctx}: label '{label.value}' is not available for kind '{kind.value}'")
    return EntryMappingConfig(
        mapping_id=mapping_id,
        kind=kind,
        enabled=enabled,
        destination=destination,
        source=_require_str(entry, "source", context=ctx),
        label=label,
    )


def load_config(path: Path, *, allow_synthetic_loopback: bool = False) -> PublisherConfig:
    """Load and strictly validate company publisher configuration from JSON."""
    try:
        raw_obj: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigValidationError(f"failed to read config file: {exc}") from exc
    if not isinstance(raw_obj, Mapping):
        raise ConfigValidationError("config root must be a JSON object")
    return parse_config(raw_obj, allow_synthetic_loopback=allow_synthetic_loopback)


def parse_config(
    raw: Mapping[str, object],
    *,
    allow_synthetic_loopback: bool = False,
) -> PublisherConfig:
    """Parse and strictly validate a publisher configuration mapping."""
    schema_version = raw.get("schema_version")
    if schema_version != CONFIG_SCHEMA_VERSION:
        raise ConfigValidationError(f"unsupported config schema_version: {schema_version!r}")

    company_key = _require_str(raw, "company_key", context="config")
    if not _COMPANY_KEY_RE.match(company_key):
        raise ConfigValidationError("config: 'company_key' must be lowercase kebab-case")

    site_fqdn = _require_str(raw, "site_fqdn", context="config").lower()
    effective_loopback = allow_synthetic_loopback and is_synthetic_domain(site_fqdn)
    erpnext_base_url = validate_erp_origin(
        _require_str(raw, "erpnext_base_url", context="config"),
        expected_site_fqdn=site_fqdn,
        allow_synthetic_loopback=effective_loopback,
    )
    accounting_company = _require_str(raw, "accounting_company", context="config")
    expected_source_user = _require_str(raw, "expected_source_user", context="config")
    expected_display_name_field = _require_str(raw, "expected_display_name_field", context="config")
    if expected_display_name_field not in APPROVED_DISPLAY_NAME_FIELDS:
        raise ConfigValidationError(
            f"config: 'expected_display_name_field' must be an approved display-name field, got {expected_display_name_field!r}"
        )

    timezone = _require_str(raw, "timezone", context="config")
    try:
        ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise ConfigValidationError(f"config: invalid IANA timezone '{timezone}'") from exc

    google_api_base_url = validate_google_origin(
        str(raw.get("google_api_base_url", "https://www.googleapis.com/calendar/v3")),
        role=GoogleEndpointRole.CALENDAR_API,
        label="google_api_base_url",
        allow_synthetic_loopback=effective_loopback,
    )
    google_oauth_token_url = validate_google_origin(
        str(raw.get("google_oauth_token_url", "https://oauth2.googleapis.com/token")),
        role=GoogleEndpointRole.OAUTH_TOKEN,
        label="google_oauth_token_url",
        allow_synthetic_loopback=effective_loopback,
    )
    google_oauth_revoke_url = validate_google_origin(
        str(raw.get("google_oauth_revoke_url", "https://oauth2.googleapis.com/revoke")),
        role=GoogleEndpointRole.OAUTH_REVOKE,
        label="google_oauth_revoke_url",
        allow_synthetic_loopback=effective_loopback,
    )
    expected_google_account = _require_str(raw, "expected_google_account", context="config").lower()

    raw_mappings = raw.get("mappings")
    if not isinstance(raw_mappings, list) or not raw_mappings:
        raise ConfigValidationError("config: 'mappings' must be a non-empty list")

    mappings: list[MappingConfig] = []
    seen_ids: set[str] = set()
    destinations: dict[str, CalendarDestination] = {}
    for index, entry in enumerate(raw_mappings):
        ctx = f"mappings[{index}]"
        if not isinstance(entry, Mapping):
            raise ConfigValidationError(f"{ctx} must be an object")
        mapping = _parse_mapping(entry, ctx=ctx)
        if mapping.mapping_id in seen_ids:
            raise ConfigValidationError(f"{ctx}: duplicate mapping_id '{mapping.mapping_id}'")
        seen_ids.add(mapping.mapping_id)
        calendar_id = mapping.destination.calendar_id
        if destinations.setdefault(calendar_id, mapping.destination) != mapping.destination:
            raise ConfigValidationError(
                f"{ctx}: calendar_id '{calendar_id}' cannot be shared across incompatible audiences"
            )
        mappings.append(mapping)

    raw_page_size = raw.get("page_size", 100)
    if not isinstance(raw_page_size, int) or isinstance(raw_page_size, bool) or not (1 <= raw_page_size <= 200):
        raise ConfigValidationError("config: 'page_size' must be an integer between 1 and 200")
    raw_timeout = raw.get("request_timeout_seconds", 15.0)
    if not isinstance(raw_timeout, (int, float)) or isinstance(raw_timeout, bool) or raw_timeout <= 0:
        raise ConfigValidationError("config: 'request_timeout_seconds' must be positive")
    raw_retries = raw.get("max_retries", 3)
    if not isinstance(raw_retries, int) or isinstance(raw_retries, bool) or not (0 <= raw_retries <= 10):
        raise ConfigValidationError("config: 'max_retries' must be an integer between 0 and 10")
    raw_ca = raw.get("ca_cert_path")
    ca_cert_path: str | None = None
    if raw_ca is not None:
        if not isinstance(raw_ca, str) or not raw_ca.strip():
            raise ConfigValidationError("config: 'ca_cert_path' must be a non-empty string when set")
        ca_cert_path = raw_ca.strip()

    return PublisherConfig(
        schema_version=CONFIG_SCHEMA_VERSION,
        company_key=company_key,
        site_fqdn=site_fqdn,
        erpnext_base_url=erpnext_base_url,
        accounting_company=accounting_company,
        expected_source_user=expected_source_user,
        expected_display_name_field=expected_display_name_field,
        timezone=timezone,
        google_api_base_url=google_api_base_url,
        google_oauth_token_url=google_oauth_token_url,
        google_oauth_revoke_url=google_oauth_revoke_url,
        expected_google_account=expected_google_account,
        mappings=tuple(mappings),
        page_size=raw_page_size,
        request_timeout_seconds=float(raw_timeout),
        max_retries=raw_retries,
        ca_cert_path=ca_cert_path,
        allow_synthetic_loopback=effective_loopback,
    )
