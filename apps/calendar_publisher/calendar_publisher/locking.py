"""Exclusive nonblocking process lock outside the state directory."""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from calendar_publisher.models import TransientOperationError


@contextmanager
def exclusive_run_lock(lock_path: Path | None, *, host_lock_held: bool) -> Iterator[None]:
    """Acquire a nonblocking exclusive advisory flock when not exclusively held by the guest host.

    When lock_path is explicitly provided alongside host_lock_held=False, acquires LOCK_EX | LOCK_NB
    and fails fast with TransientOperationError if another invocation holds the lock.
    """
    if lock_path is None:
        if host_lock_held:
            yield
            return
        yield
        return

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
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
