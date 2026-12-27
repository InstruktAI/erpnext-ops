"""Exclusive nonblocking process lock outside the durable state directory."""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from calendar_publisher.models import ConfigValidationError, TransientOperationError


def resolve_effective_lock_path(
    explicit_lock_path: Path | None,
    *,
    state_dir: Path,
    company_key: str,
    app_id: str,
    host_lock_held: bool,
) -> Path | None:
    """Resolve the exclusive lock file outside state_dir; every standalone run obtains a lock."""
    if explicit_lock_path is not None:
        resolved_lock = explicit_lock_path.resolve()
        resolved_state = state_dir.resolve()
        if resolved_lock.parent == resolved_state or resolved_state in resolved_lock.parents:
            raise ConfigValidationError("exclusive lock file must reside outside the durable state directory")
        return resolved_lock
    if host_lock_held:
        return None
    return state_dir.resolve().parent / f".{company_key}-{app_id}.lock"


@contextmanager
def exclusive_run_lock(
    lock_path: Path | None,
    *,
    state_dir: Path,
    company_key: str,
    app_id: str,
    host_lock_held: bool,
) -> Iterator[None]:
    """Acquire a nonblocking exclusive advisory flock unless held by the guest supervisor."""
    effective_path = resolve_effective_lock_path(
        lock_path,
        state_dir=state_dir,
        company_key=company_key,
        app_id=app_id,
        host_lock_held=host_lock_held,
    )
    if effective_path is None:
        yield
        return

    effective_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(effective_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise TransientOperationError("exclusive run lock is already held by another invocation") from exc
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
