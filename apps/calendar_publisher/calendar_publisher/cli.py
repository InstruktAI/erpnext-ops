"""Bounded one-shot runtime CLI aligned with the Instrukt guest application contract."""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from calendar_publisher.engine import RuntimePaths, execute_command
from calendar_publisher.models import (
    PACKAGE_NAME,
    SYNTHETIC_LOOPBACK_ENV,
    BoundedResult,
    CommandName,
    ExitCode,
    FailureClass,
    ResultStatus,
    RunMetrics,
)
from calendar_publisher.state_and_alerts import (
    AlertSink,
    InstruktEventsAlertSink,
    StderrRedactedAlertSink,
    write_result_file,
)


def _resolve_path(cli_value: str | None, env: Mapping[str, str], env_key: str) -> Path | None:
    raw = cli_value if cli_value is not None else env.get(env_key)
    if raw is None or not raw.strip():
        return None
    return Path(raw.strip())


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PACKAGE_NAME,
        description="Bounded one-way ERPNext calendar publisher.",
    )
    parser.add_argument(
        "command",
        choices=[cmd.value for cmd in CommandName],
        help="Bounded operation to run.",
    )
    parser.add_argument("--config", help="Path to read-only company publisher config JSON.")
    parser.add_argument("--credentials-dir", help="Path to read-only credential slots directory.")
    parser.add_argument("--credential-updates-dir", help="Path to writable rotated credential output directory.")
    parser.add_argument("--state-dir", help="Path to scoped durable state directory.")
    parser.add_argument("--result-file", help="Path to write bounded redacted result JSON.")
    parser.add_argument("--lock-file", help="Path to exclusive run lock file (outside state-dir).")
    parser.add_argument("--envelope-key-file", help="Standalone AES-GCM envelope key file.")
    parser.add_argument("--new-envelope-key-file", help="Replacement AES-GCM key file for rotate-key.")
    parser.add_argument("--dry-run", action="store_true", help="Preview cleanup without deleting events.")
    parser.add_argument("--mapping", help="Limit cleanup to this one mapping_id.")
    parser.add_argument("--emit-instrukt-alerts", action="store_true", help="Emit failures to `instrukt events alert`.")
    parser.add_argument(
        "--alert-binary", default="instrukt", help="Alert CLI binary when --emit-instrukt-alerts is set."
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    alert_sink: AlertSink | None = None,
) -> int:
    """Single typed startup seam parsing CLI flags and INSTRUKT_APP_* environment variables once."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    environ = env if env is not None else os.environ
    if args.mapping is not None and args.command != CommandName.CLEANUP.value:
        parser.error("--mapping applies to cleanup only")

    config_file = _resolve_path(args.config, environ, "INSTRUKT_APP_CONFIG_FILE")
    credentials_dir = _resolve_path(args.credentials_dir, environ, "INSTRUKT_APP_CREDENTIALS_DIR")
    state_dir = _resolve_path(args.state_dir, environ, "INSTRUKT_APP_STATE_DIR")
    credential_updates_dir = _resolve_path(args.credential_updates_dir, environ, "INSTRUKT_APP_CREDENTIAL_UPDATES_DIR")
    result_file = _resolve_path(args.result_file, environ, "INSTRUKT_APP_RESULT_FILE")
    lock_file = _resolve_path(args.lock_file, environ, "ERPNEXT_CALENDAR_PUBLISHER_LOCK_FILE")
    envelope_key_file = _resolve_path(args.envelope_key_file, environ, "ERPNEXT_CALENDAR_PUBLISHER_KEY_FILE")
    new_key_file = Path(args.new_envelope_key_file) if args.new_envelope_key_file else None
    host_lock_held = environ.get("INSTRUKT_APP_LOCK_HELD") == "1"
    allow_synthetic_loopback = environ.get(SYNTHETIC_LOOPBACK_ENV) == "1"
    app_id = environ.get("INSTRUKT_APP_PACKAGE") or PACKAGE_NAME

    if config_file is None or credentials_dir is None or state_dir is None:
        result = BoundedResult(
            status=ResultStatus.FAILED,
            failure_class=FailureClass.CONFIG_ERROR,
            retryable=False,
            state_dirty=False,
            metrics=RunMetrics(errors=1),
        )
        write_result_file(result_file, result)
        print(
            "error: config, credentials-dir, and state-dir are required via flags or INSTRUKT_APP_* environment",
            file=sys.stderr,
        )
        return int(ExitCode.CONFIG_ERROR)

    paths = RuntimePaths(
        config_file=config_file,
        credentials_dir=credentials_dir,
        state_dir=state_dir,
        credential_updates_dir=credential_updates_dir,
        result_file=result_file,
        lock_file=lock_file,
        host_lock_held=host_lock_held,
        envelope_key_file=envelope_key_file,
        app_id=app_id,
        allow_synthetic_loopback=allow_synthetic_loopback,
    )
    sink: AlertSink = (
        alert_sink
        if alert_sink is not None
        else (
            InstruktEventsAlertSink(binary=args.alert_binary)
            if args.emit_instrukt_alerts
            else StderrRedactedAlertSink()
        )
    )
    outcome = execute_command(
        CommandName(args.command),
        paths,
        dry_run=bool(args.dry_run),
        cleanup_mapping_id=args.mapping,
        new_envelope_key_file=new_key_file,
        alert_sink=sink,
    )
    if outcome.preview_lines:
        print("\n".join(outcome.preview_lines))
        print(outcome.api_calls.to_logfmt(), file=sys.stderr)
    else:
        print(json.dumps(outcome.to_cli_summary(), sort_keys=True))
    return int(outcome.exit_code)
