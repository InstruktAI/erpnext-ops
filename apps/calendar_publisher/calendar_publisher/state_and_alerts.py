"""Minimal earned durable state (unresolved cleanup backlog), redacted result writer, and bounded alert sinks."""

import json
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol, TextIO

from calendar_publisher.crypto import atomic_write_private_file
from calendar_publisher.models import (
    MIN_ROLLBACK_STATE_VERSION,
    STATE_SCHEMA_VERSION,
    BoundedResult,
    FailureClass,
    PublisherState,
    RedactedAlert,
    StateCompatibilityError,
)

STATE_FILENAME = "state.json"
ALERT_COMMAND_TIMEOUT_SECONDS = 10.0


class AlertSink(Protocol):
    """Protocol for delivering redacted operator alerts without business or secret content."""

    def emit(self, alert: RedactedAlert) -> bool: ...


class CollectingAlertSink:
    """In-memory alert sink used by in-process callers that inspect emitted redacted alerts."""

    def __init__(self) -> None:
        self.alerts: list[RedactedAlert] = []

    def emit(self, alert: RedactedAlert) -> bool:
        self.alerts.append(alert)
        return True


def format_redacted_alert_logfmt(alert: RedactedAlert, *, delivery_failed: bool = False) -> str:
    """Format one redacted logfmt diagnostic line containing zero business or secret fields."""
    parts = [
        "event=calendar_publisher_alert",
        f"episode_key={alert.episode_key}",
        f"company_key={alert.company_key}",
        f"mapping_id={alert.mapping_id}",
        f"failure_class={alert.failure_class.value}",
        f"retryable={str(alert.retryable).lower()}",
        f"freshness={alert.freshness}",
        f"recovery_action={alert.recovery_action}",
    ]
    if delivery_failed:
        parts.append("alert_delivery_failed=true")
    return " ".join(parts)


class StderrRedactedAlertSink:
    """Default production CLI sink emitting structured redacted logfmt alerts to stderr."""

    def __init__(self, *, stream: TextIO | None = None) -> None:
        self._stream = stream

    def emit(self, alert: RedactedAlert) -> bool:
        target = self._stream if self._stream is not None else sys.stderr
        try:
            target.write(format_redacted_alert_logfmt(alert) + "\n")
            target.flush()
        except OSError:
            return False
        return True


class InstruktEventsAlertSink:
    """Redacted alert sink forwarding to `instrukt events alert` via bounded argv invocation without shell."""

    def __init__(
        self,
        *,
        binary: str = "instrukt",
        timeout_seconds: float = ALERT_COMMAND_TIMEOUT_SECONDS,
        fallback_stream: TextIO | None = None,
    ) -> None:
        self._binary = binary
        self._timeout = timeout_seconds
        self._fallback_stream = fallback_stream

    def emit(self, alert: RedactedAlert) -> bool:
        # `instrukt events alert` has no Python binding; invoke via explicit argv list with a strict timeout.
        summary = (
            f"calendar-publisher failure={alert.failure_class.value} "
            f"mapping={alert.mapping_id} retryable={str(alert.retryable).lower()} "
            f"freshness={alert.freshness} action={alert.recovery_action}"
        )
        delivered = False
        try:
            proc = subprocess.run(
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
                timeout=self._timeout,
            )
            delivered = proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            delivered = False
        if not delivered:
            target = self._fallback_stream if self._fallback_stream is not None else sys.stderr
            try:
                target.write(format_redacted_alert_logfmt(alert, delivery_failed=True) + "\n")
                target.flush()
            except OSError:
                pass
        return delivered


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
    """Load and validate minimal durable state (missing file yields clean cold-recovery state)."""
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

    raw_unresolved = raw_obj.get("unresolved_cleanup", [])
    if not isinstance(raw_unresolved, list) or not all(
        isinstance(item, str) and item.strip() for item in raw_unresolved
    ):
        raise StateCompatibilityError("durable state unresolved_cleanup must be a list of non-empty strings")

    return PublisherState(
        schema_version=raw_version,
        unresolved_cleanup=tuple(sorted(set(raw_unresolved))),
    )


def save_state(state_dir: Path, state: PublisherState) -> None:
    """Atomically write durable state.json with 0600 permissions."""
    ensure_state_dir_clean(state_dir)
    payload = (json.dumps(state.to_dict(), sort_keys=True, indent=2) + "\n").encode("utf-8")
    atomic_write_private_file(state_dir / STATE_FILENAME, payload)


def write_result_file(result_path: Path | None, result: BoundedResult) -> None:
    """Atomically write the bounded redacted result JSON expected by the guest supervisor."""
    if result_path is None:
        return
    payload = (json.dumps(result.to_dict(), sort_keys=True, indent=2) + "\n").encode("utf-8")
    atomic_write_private_file(result_path, payload)
