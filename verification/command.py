"""Run command-line programs and show each one, so a run's log reads as its own transcript.

Docker, Compose and git have no Python interface in this project, so they run as
subprocesses. Values that must stay out of a log travel in the environment.
"""

import os
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path


def show(command: Sequence[str]) -> None:
    print(f"$ {shlex.join(command)}", flush=True)


def run(*command: str, environment: Mapping[str, str] | None = None, directory: Path | None = None) -> None:
    show(command)
    subprocess.run(command, check=True, cwd=directory, env={**os.environ, **(environment or {})})


def run_quietly(
    *command: str, environment: Mapping[str, str] | None = None, directory: Path | None = None, tail: int = 200
) -> None:
    """Run a program whose output only matters when it fails, and show its last lines then."""
    show(command)
    completed = subprocess.run(
        command,
        check=False,
        cwd=directory,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, **(environment or {})},
    )
    if completed.returncode:
        print("\n".join(completed.stdout.splitlines()[-tail:]), flush=True)
    completed.check_returncode()


def read(*command: str, environment: Mapping[str, str] | None = None, directory: Path | None = None) -> str:
    completed = subprocess.run(
        command,
        check=True,
        cwd=directory,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, **(environment or {})},
    )
    return completed.stdout


def attempt(*command: str) -> subprocess.CompletedProcess[str]:
    """Run a program whose failure is an answer the caller reads."""
    return subprocess.run(command, check=False, capture_output=True, text=True)


def succeeds(*command: str) -> bool:
    return attempt(*command).returncode == 0
