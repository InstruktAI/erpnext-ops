"""The repository's tasks: install, format, lint, test and e2e.

The Makefile and the workflows call these by name and hold no logic of their own.

Usage: python -m tools.tasks <install|format|lint|test|e2e>
"""

import subprocess
import sys
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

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


def e2e() -> None:
    """Run integration acceptance tests against a dedicated sandbox ERPNext site."""
    run("uv", "run", "--frozen", "pytest", "-m", "integration")


TASKS: dict[Task, Callable[[], None]] = {
    Task.INSTALL: install,
    Task.FORMAT: format_code,
    Task.LINT: lint,
    Task.TEST: test,
    Task.E2E: e2e,
}


def main(arguments: list[str]) -> int:
    if len(arguments) != 1 or arguments[0] not in TASKS:
        print((__doc__ or "").strip().splitlines()[-1], file=sys.stderr)
        return 2
    try:
        TASKS[Task(arguments[0])]()
    except subprocess.CalledProcessError as error:
        return error.returncode or 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
