"""Bounded atomic health state, redacted guest result file writer, and redacted alert boundary."""

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from calendar_publisher.crypto import atomic_write_private_file
from calendar_publisher.models import (
    MIN_ROLLBACK_STATE_VERSION,
    STATE_SCHEMA_VERSION,
    AuthHealth,
    BoundedResult,
    FailureClass,
    PublisherState,
    RedactedAlert,
    ResultStatus,
    StateCompatibilityError,
)

STATE_FILENAME = "state.json"


class AlertSink(Protocol):
    """Protocol for delivering redacted operator alerts without business or secret content."""

    def emit(self, alert: RedactedAlert) -> None: ...


class CollectingAlertSink:
    """In-memory alert sink used by callers and tests that inspect emitted redacted alerts."""

    def __init__(self) -> None:
        self.alerts: list[RedactedAlert] = []

    def emit(self, alert: RedactedAlert) -> None:
        self.alerts.append(alert)


class InstruktEventsAlertSink:
    """Redacted alert sink forwarding to `instrukt events alert` via argv without shell interpolation."""

    def __init__(self, *, binary: str = "instrukt") -> None:
        self._binary = binary

    def emit(self, alert: RedactedAlert) -> None:
        # `instrukt events alert` has no Python binding; invoke via explicit argv list without shell.
        summary = (
            f"calendar-publisher failure={alert.failure_class.value} "
            f"mapping={alert.mapping_id} retryable={str(alert.retryable).lower()} "
            f"freshness={alert.freshness} action={alert.recovery_action}"
        )
        subprocess.run(
            [
                self._binary,
                "events",
                "alert",
                "--key",
                alert.episode_key,
                "--summary",
                summary,
            ],
            check=False,
            capture_output=True,
            text=True,
        )


def build_redacted_alert(
    *,
    company_key: str,
    mapping_id: str,
    failure_class: FailureClass,
    freshness: str,
    retryable: bool,
) -> RedactedAlert:
    """Construct a redacted alert carrying zero employee names, titles, payloads, or secrets."""
    recovery_map: dict[FailureClass, str] = {
        FailureClass.AUTH_ERROR: "reauthorize-runtime-credential-and-run-check",
        FailureClass.CONFIG_ERROR: "fix-company-configuration-and-run-check",
        FailureClass.PERMISSION_ERROR: "verify-source-and-calendar-acl-permissions",
        FailureClass.STATE_ERROR: "inspect-state-schema-or-run-cold-recovery",
        FailureClass.PROVIDER_ERROR: "inspect-calendar-ownership-and-reconcile",
        FailureClass.TRANSIENT: "retry-on-next-bounded-run",
        FailureClass.TIMEOUT: "retry-on-next-bounded-run",
        FailureClass.RUNTIME_ERROR: "inspect-service-diagnostics-and-retry",
        FailureClass.INVALID_RESULT: "inspect-service-diagnostics-and-retry",
        FailureClass.NONE: "none",
    }
    episode_key = f"calendar-publisher:{company_key}:{mapping_id}:{failure_class.value}"
    return RedactedAlert(
        episode_key=episode_key,
        failure_class=failure_class,
        company_key=company_key,
        mapping_id=mapping_id,
        freshness=freshness,
        retryable=retryable,
        recovery_action=recovery_map[failure_class],
    )


def ensure_state_dir_clean(state_dir: Path) -> None:
    """Enforce guest contract: no symlinks or *.lock files inside the durable state directory."""
    if not state_dir.exists():
        return
    if state_dir.is_symlink():
        raise StateCompatibilityError("state directory must not be a symlink")
    for child in state_dir.iterdir():
        if child.is_symlink():
            raise StateCompatibilityError(f"symlinks are forbidden in state directory: {child.name}")
        if child.name.endswith(".lock"):
            raise StateCompatibilityError(f"lock files are forbidden inside state directory: {child.name}")


def load_state(state_dir: Path) -> PublisherState:
    """Load and validate bounded publisher state (empty directory yields clean cold-recovery state)."""
    ensure_state_dir_clean(state_dir)
    path = state_dir / STATE_FILENAME
    if not path.exists():
        return PublisherState()
    try:
        raw_obj: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StateCompatibilityError("durable state file is unreadable or corrupt JSON") from exc
    if not isinstance(raw_obj, Mapping):
        raise StateCompatibilityError("durable state root must be a JSON object")

    raw_version = raw_obj.get("schema_version")
    if (
        not isinstance(raw_version, int)
        or isinstance(raw_version, bool)
        or raw_version < MIN_ROLLBACK_STATE_VERSION
        or raw_version > STATE_SCHEMA_VERSION
    ):
        raise StateCompatibilityError(f"incompatible state schema_version: {raw_version!r}")

    try:
        last_status = ResultStatus(str(raw_obj.get("last_status", ResultStatus.OK.value)))
        last_failure = FailureClass(str(raw_obj.get("last_failure_class", FailureClass.NONE.value)))
        auth_health = AuthHealth(str(raw_obj.get("auth_health", AuthHealth.UNKNOWN.value)))
    except ValueError as exc:
        raise StateCompatibilityError("durable state contains invalid status or health enum") from exc

    raw_active = raw_obj.get("active_mappings", [])
    if not isinstance(raw_active, list) or not all(isinstance(m, str) for m in raw_active):
        raise StateCompatibilityError("durable state active_mappings must be a list of strings")

    def _opt_str(key: str) -> str | None:
        val = raw_obj.get(key)
        return val if isinstance(val, str) and val else None

    def _non_neg_int(key: str) -> int:
        val = raw_obj.get(key, 0)
        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            raise StateCompatibilityError(f"durable state field '{key}' must be a non-negative integer")
        return val

    return PublisherState(
        schema_version=raw_version,
        last_run_at=_opt_str("last_run_at"),
        last_successful_scan_at=_opt_str("last_successful_scan_at"),
        last_status=last_status,
        last_failure_class=last_failure,
        consecutive_failures=_non_neg_int("consecutive_failures"),
        oldest_discrepancy_at=_opt_str("oldest_discrepancy_at"),
        outstanding_work=_non_neg_int("outstanding_work"),
        cleanup_backlog=_non_neg_int("cleanup_backlog"),
        auth_health=auth_health,
        api_calls_last_run=_non_neg_int("api_calls_last_run"),
        active_mappings=tuple(raw_active),
    )


def save_state(state_dir: Path, state: PublisherState) -> None:
    """Atomically write bounded publisher state.json with 0600 permissions."""
    ensure_state_dir_clean(state_dir)
    payload = (json.dumps(state.to_dict(), sort_keys=True, indent=2) + "\n").encode("utf-8")
    atomic_write_private_file(state_dir / STATE_FILENAME, payload)


def write_result_file(result_path: Path | None, result: BoundedResult) -> None:
    """Atomically write the bounded redacted result JSON expected by the guest supervisor."""
    if result_path is None:
        return
    payload = (json.dumps(result.to_dict(), sort_keys=True, indent=2) + "\n").encode("utf-8")
    atomic_write_private_file(result_path, payload)
