"""Decide which delivery checks a pull request owes, and whether it met them.

Usage: python -m tools.delivery <scope|conclude>

`scope` compares the pull request's head with its base and hands the owed checks
to the workflow. `conclude` compares what the jobs did with what was owed. Both
run in `.github/workflows/delivery.yml` and leave their reasons in its summary.
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import cast
from urllib.parse import quote

import requests

from tools.tasks import Check
from verification import bench_image

NOTHING: frozenset[Check] = frozenset()
MISSIONS = frozenset({Check.BASELINE, Check.UPGRADE})
EVERYTHING = frozenset(Check)

JsonObject = dict[str, object]


class Gate(StrEnum):
    """The names the last job reports under.

    A base branch requires the first before it takes a change. A pull request
    that leaves its checks to integration reports under the second, so that its
    commit still lacks the required one.
    """

    DELIVERY = "delivery"
    DEFERRED = "delivery checks left to integration"


@dataclass(frozen=True)
class Area:
    """A part of the repository whose effect is known to end at some of the checks."""

    paths: tuple[str, ...]
    owes: frozenset[Check]
    why: str


# What is named here owes less than everything. Shared configuration, the task
# runner and this gate are left out on purpose, and so is every path nobody knows.
AREAS = (
    Area(
        ("apps/calendar_publisher/", "tests/calendar_publisher/"),
        frozenset({Check.PUBLISHER}),
        "the publisher runs outside the sites",
    ),
    Area(
        ("apps/site_blueprint/",),
        EVERYTHING,
        "the sites run it, and the publisher's tests answer with its code",
    ),
    Area(("image/",), MISSIONS, "the sites run on it"),
    Area(("tests/site_provisioning/",), frozenset({Check.BASELINE}), "these tests run against a site"),
    Area(("verification/", ".github/workflows/verify.yml"), MISSIONS, "every mission runs through it"),
    Area(("tests/delivery/", "package.json", "package-lock.json"), NOTHING, "only the fast checks use it"),
    Area(
        ("docs/", "README.md", "UPGRADING.md", "LICENSE", "AGENTS.md", "AGENTS.master.md", "CLAUDE.md"),
        NOTHING,
        "documents run nowhere",
    ),
    Area(("plugins/", ".claude-plugin/"), NOTHING, "the fast checks validate the plugin"),
    Area(
        (
            ".github/workflows/ci.yml",
            ".github/workflows/codeql.yml",
            ".github/workflows/dep-review.yml",
            ".github/workflows/image.yml",
            "renovate.json",
            "instrukt.yaml",
        ),
        NOTHING,
        "no delivery check reads it",
    ),
)
UNLIMITED = Area((), EVERYTHING, "shared or unknown, so everything is owed")


class Command(StrEnum):
    SCOPE = "scope"
    CONCLUDE = "conclude"


class DeliveryError(RuntimeError):
    """The pull request cannot be judged, or did not meet what it owes."""


def _report(*lines: str) -> None:
    """Show the lines in the log and in the run's summary."""
    text = "\n".join(lines)
    print(text, flush=True)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write(f"{text}\n\n")


def _git(*arguments: str) -> str:
    # git has no Python interface in this project.
    completed = subprocess.run(("git", *arguments), check=True, stdout=subprocess.PIPE, text=True)
    return completed.stdout


def changed_paths(base: str) -> list[str] | None:
    """List what differs from the base; a moved file counts at both its places. None when git cannot tell."""
    try:
        ancestor = _git("merge-base", base, "HEAD").strip()
        listed = _git("diff", "--name-only", "--no-renames", "-z", ancestor, "HEAD")
    except subprocess.CalledProcessError:
        return None
    return [path for path in listed.split("\0") if path] or None


def area_of(path: str) -> Area:
    for area in AREAS:
        if any(path.startswith(known) if known.endswith("/") else path == known for known in area.paths):
            return area
    return UNLIMITED


def _requires_delivery(repository: str, branch: str) -> bool:
    """Whether GitHub refuses a change to the branch that lacks the delivery check; False when it does not say."""
    # requests, because PyGithub reads required checks from an endpoint only administrators may use.
    try:
        answer = requests.get(
            f"{os.environ['GITHUB_API_URL']}/repos/{repository}/branches/{quote(branch, safe='')}",
            headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"},
            timeout=30,
        )
        answer.raise_for_status()
        required = answer.json()["protection"]["required_status_checks"]
        return required["enforcement_level"] != "off" and Gate.DELIVERY in required["contexts"]
    except (requests.RequestException, KeyError, TypeError) as error:
        print(f"the required checks of {branch} are unknown: {type(error).__name__}", flush=True)
        return False


def scope() -> None:
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    head, base = event["pull_request"]["head"], event["pull_request"]["base"]
    if _git("rev-parse", "HEAD").strip() != head["sha"]:
        raise DeliveryError(f"the checkout is not at the pull request's head {head['sha']}")

    changed = changed_paths(base["sha"])
    areas = {path: area_of(path) for path in changed or []}
    owed = frozenset[Check]().union(*(area.owes for area in areas.values())) if changed else EVERYTHING
    image = changed is None or any(path.startswith(f"{part}/") for path in changed for part in bench_image.INPUTS)

    ours = head["repo"] is not None and head["repo"]["full_name"] == base["repo"]["full_name"]
    on_work_branch = ours and head["ref"].endswith("/work")
    deferred = on_work_branch and _requires_delivery(base["repo"]["full_name"], base["ref"])

    # Paths are the author's text: quoted, none of them can start a line of its own.
    _report(
        f"### Delivery checks for {head['sha']}",
        "",
        f"Owed: {', '.join(sorted(owed)) or 'none'}",
        "",
        *(
            f"- {json.dumps(path)}: {', '.join(sorted(area.owes)) or 'none'}, because {area.why}"
            for path, area in sorted(areas.items())
        ),
        *(() if changed else ("- git shows no difference with the base to judge by, so everything is owed",)),
    )
    if deferred:
        _report(
            f"This is work in progress. `{base['ref']}` requires `{Gate.DELIVERY}`, so integration runs these checks."
        )
    elif on_work_branch:
        _report(
            f"`{base['ref']}` is not known to require `{Gate.DELIVERY}`, so this work branch runs its checks itself."
        )

    runs = NOTHING if deferred else owed
    outputs = {
        "gate": Gate.DEFERRED if deferred else Gate.DELIVERY,
        "image": json.dumps(image),
        "publisher": json.dumps(Check.PUBLISHER in runs),
        "missions": json.dumps(sorted(runs & MISSIONS)),
    }
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.writelines(f"{name}={value}\n" for name, value in outputs.items())


def conclude() -> None:
    """Accept only success for what was owed; a job that was skipped or cancelled met nothing."""
    needs = cast(dict[str, JsonObject], json.loads(os.environ["NEEDS"]))
    results = {job: str(need["result"]) for job, need in needs.items()}
    if results["scope"] != "success":
        raise DeliveryError(f"nothing was judged, because the scope job ended as {results['scope']}")
    outputs = cast(dict[str, str], needs["scope"]["outputs"])
    owed = {"publisher": outputs["publisher"] == "true", "mission": outputs["missions"] != "[]"}
    _report(
        f"### {outputs['gate']}",
        "",
        *(f"- {job}: {results[job] if due else 'not run here'}" for job, due in owed.items()),
    )
    unmet = sorted(job for job, due in owed.items() if due and results[job] != "success")
    if unmet:
        raise DeliveryError(f"owed and not met: {', '.join(unmet)}")


COMMANDS: dict[Command, Callable[[], None]] = {Command.SCOPE: scope, Command.CONCLUDE: conclude}


def main(arguments: list[str]) -> int:
    if len(arguments) != 1 or arguments[0] not in COMMANDS:
        print("Usage: python -m tools.delivery <scope|conclude>", file=sys.stderr)
        return 2
    try:
        COMMANDS[Command(arguments[0])]()
    except DeliveryError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
