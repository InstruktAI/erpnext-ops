"""The repository's tasks: install, format, lint, build, test, e2e and release.

The Makefile and the workflows call these by name and hold no logic of their own.

Usage: python -m tools.tasks <install|format|lint|build|test|e2e|release> [version]
"""

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from github import Auth, Github, UnknownObjectException
from github.Repository import Repository

from tools.build_skill import ROOT, BuildError, build

PLUGIN = "erpnext"
CLAUDE = ROOT / "node_modules" / ".bin" / "claude"
VERSION = re.compile(r"^v\d+\.\d+\.\d+$")
LINT_PATHS = (
    "tools",
    "apps/site_blueprint",
    "apps/calendar_publisher",
    "image/install_local_app.py",
    "image/apply_frappe_patches.py",
    "tests",
    "verification",
)


class Task(StrEnum):
    INSTALL = "install"
    FORMAT = "format"
    LINT = "lint"
    BUILD = "build"
    TEST = "test"
    E2E = "e2e"
    RELEASE = "release"


@dataclass(frozen=True)
class ReleaseSettings:
    """What a release needs from its environment: who publishes, and to which repository."""

    token: str
    repository: str

    @classmethod
    def from_environment(cls) -> "ReleaseSettings":
        token = os.environ.get("GH_TOKEN", "")
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        if not token or not repository:
            raise BuildError("a release needs GH_TOKEN and GITHUB_REPOSITORY in its environment")
        return cls(token, repository)


def run(*command: str) -> None:
    # npm, uv's tool runner, git and Claude Code's plugin validator are command-line
    # programs with no Python API, so they run as subprocesses.
    subprocess.run(command, cwd=ROOT, check=True)


def nothing_staged() -> bool:
    # git has no Python API in this project; its exit status is the answer.
    return subprocess.run(("git", "diff", "--cached", "--quiet"), cwd=ROOT, check=False).returncode == 0


def install() -> None:
    """Install the pinned Claude Code, whose plugin validator the build runs."""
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


def build_plugin() -> None:
    build("0.0.0", ROOT / "dist" / PLUGIN)


def test() -> None:
    """Build and validate the plugin and run in-process functional tests."""
    build_plugin()
    validate(f"dist/{PLUGIN}", ".")
    run("uv", "run", "--frozen", "pytest", "-m", "functional")


def e2e() -> None:
    """Run integration acceptance tests against a dedicated sandbox ERPNext site."""
    run("uv", "run", "--frozen", "pytest", "-m", "integration")


def is_released(repository: Repository, version: str) -> bool:
    try:
        repository.get_git_ref(f"tags/{version}")
    except UnknownObjectException:
        return False
    return True


def release(version: str) -> None:
    """Build at `version`, commit the built plugin on main, tag it and publish the release."""
    if not VERSION.match(version):
        raise BuildError(f"version must look like v1.2.3, got '{version}'")
    settings = ReleaseSettings.from_environment()
    repository = Github(auth=Auth.Token(settings.token)).get_repo(settings.repository)
    if is_released(repository, version):
        raise BuildError(f"{version} is already released")
    lint()
    test()
    build(version.removeprefix("v"), ROOT / "plugins" / PLUGIN)
    validate(f"plugins/{PLUGIN}", ".")
    run("git", "add", f"plugins/{PLUGIN}")
    if nothing_staged():
        raise BuildError("the built plugin is identical to the released one; nothing to release")
    run("git", "config", "user.name", "github-actions[bot]")
    run("git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    run("git", "commit", "--message", f"release({PLUGIN}): {version}")
    run("git", "push", "origin", "HEAD:main")
    archive = shutil.make_archive(str(ROOT / f"{PLUGIN}-plugin-{version}"), "zip", ROOT / "plugins", PLUGIN)
    published = repository.create_git_release(
        tag=version,
        name=f"{PLUGIN} plugin {version}",
        target_commitish="main",
        generate_release_notes=True,
    )
    published.upload_asset(archive)


TASKS: dict[Task, Callable[[], None]] = {
    Task.INSTALL: install,
    Task.FORMAT: format_code,
    Task.LINT: lint,
    Task.BUILD: build_plugin,
    Task.TEST: test,
    Task.E2E: e2e,
}


def main(arguments: list[str]) -> int:
    try:
        task = Task(arguments[0]) if arguments else None
    except ValueError:
        task = None
    try:
        if task is Task.RELEASE and len(arguments) == 2:
            release(arguments[1])
        elif task in TASKS and len(arguments) == 1:
            TASKS[task]()
        else:
            print((__doc__ or "").strip().splitlines()[-1], file=sys.stderr)
            return 2
    except BuildError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        return error.returncode or 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
