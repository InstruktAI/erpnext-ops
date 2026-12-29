"""The repository's tasks: install, format, lint, test and e2e.

The Makefile and the workflows call these by name and hold no logic of their own.

`e2e` runs the delivery checks. They start ERPNext and take most of an hour, so
CI is their routine caller; naming one runs it alone.

Usage: python -m tools.tasks <install|format|lint|test|e2e [publisher|baseline|upgrade]>
"""

import json
import subprocess
import sys
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

from verification.mission import BASELINE, UPGRADE

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = "plugins/erpnext"
CLAUDE = ROOT / "node_modules" / ".bin" / "claude"
LINT_PATHS = (
    "tools",
    "apps/site_blueprint",
    "apps/calendar_publisher",
    "image/install_local_app.py",
    "image/apply_frappe_patches.py",
    "image/check_guarded_routes.py",
    "tests",
    "verification",
)


class Task(StrEnum):
    INSTALL = "install"
    FORMAT = "format"
    LINT = "lint"
    TEST = "test"
    E2E = "e2e"


class Check(StrEnum):
    """What stands between a candidate and its delivery."""

    PUBLISHER = "publisher"
    BASELINE = "baseline"
    UPGRADE = "upgrade"


def run(*command: str) -> None:
    # npm, uv's tool runner and Claude Code's plugin validator are command-line
    # programs with no Python API, so they run as subprocesses.
    subprocess.run(command, cwd=ROOT, check=True)


def install() -> None:
    """Install the pinned Claude Code, whose plugin validator the tests run."""
    run("npm", "ci")


def format_code() -> None:
    run("uv", "run", "--frozen", "ruff", "format", *LINT_PATHS)


def lint() -> None:
    run("uv", "run", "--frozen", "ruff", "check", *LINT_PATHS)
    run("uv", "run", "--frozen", "ruff", "format", "--check", *LINT_PATHS)
    run("uv", "run", "--frozen", "mypy", *LINT_PATHS)


def validate(*paths: str) -> None:
    for path in paths:
        run(str(CLAUDE), "plugin", "validate", path)


def test() -> None:
    """Validate the committed plugin and its catalog and run in-process functional tests."""
    validate(PLUGIN, ".")
    run("uv", "run", "--frozen", "pytest", "-m", "functional")


def publisher() -> None:
    """Install the publisher's release twice and run it for two companies; it needs no ERPNext site."""
    run("uv", "run", "--frozen", "pytest", "-m", "process")


def mission(name: str) -> None:
    run("uv", "run", "--frozen", "python", "-m", "verification", "--mission", json.dumps(name))


def baseline() -> None:
    """Try a fresh company and the integration suite on a disposable ERPNext."""
    mission(BASELINE)


def upgrade() -> None:
    """Take a working company from the previous release to this one and back, then run the same suite."""
    mission(UPGRADE)


CHECKS: dict[Check, Callable[[], None]] = {
    Check.PUBLISHER: publisher,
    Check.BASELINE: baseline,
    Check.UPGRADE: upgrade,
}


def e2e(*names: str) -> None:
    for check in [Check(name) for name in names] or list(Check):
        CHECKS[check]()


TASKS: dict[Task, Callable[..., None]] = {
    Task.INSTALL: install,
    Task.FORMAT: format_code,
    Task.LINT: lint,
    Task.TEST: test,
    Task.E2E: e2e,
}


def main(arguments: list[str]) -> int:
    known = bool(arguments) and arguments[0] in TASKS
    options = set(CHECKS) if arguments[:1] == [Task.E2E] else set()
    if not known or not options.issuperset(arguments[1:]):
        print((__doc__ or "").strip().splitlines()[-1], file=sys.stderr)
        return 2
    try:
        TASKS[Task(arguments[0])](*arguments[1:])
    except subprocess.CalledProcessError as error:
        return error.returncode or 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
