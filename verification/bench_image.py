"""The bench image as a release: its one build definition, when it must advance, and its publication.

Usage: python -m verification.bench_image <check|publish> [--subject DIRECTORY]

`check` refuses a candidate that changes the image without giving it a new
release. `publish` pushes the subject's image, unless its release is already
there, and proves the labels and provenance the registry then holds.
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import cast

from verification.command import attempt, read, run, succeeds
from verification.mission import UPGRADE, load

DEFINITION = "image/docker-bake.hcl"
BAKE = ("docker", "buildx", "bake", "--file", DEFINITION)
INPUTS = ("image", "apps/site_blueprint")
MAIN = "refs/remotes/origin/main"
RELEASE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
BLUEPRINT_VERSION = re.compile(r'^__version__ = "([^"]+)"$', re.MULTILINE)


class ReleaseError(RuntimeError):
    """The image and the release it claims to be do not belong together."""


class Action(StrEnum):
    CHECK = "check"
    PUBLISH = "publish"


def _git(subject: Path, *arguments: str) -> tuple[str, ...]:
    return ("git", "-C", str(subject), *arguments)


def _changed(subject: Path, since: str) -> bool:
    return not succeeds(*_git(subject, "diff", "--quiet", since, "HEAD", "--", *INPUTS))


def build_facts(subject: Path) -> dict[str, str]:
    """Tell the definition what only the checkout knows; a changed tree has no revision to name."""
    source = (subject / "apps/site_blueprint/site_blueprint/__init__.py").read_text(encoding="utf-8")
    version = BLUEPRINT_VERSION.search(source)
    if version is None:
        raise ReleaseError("site_blueprint declares no version")
    facts = {"SITE_BLUEPRINT_VERSION": version[1]}
    if not read(*_git(subject, "status", "--porcelain")).strip():
        facts["REVISION"] = read(*_git(subject, "rev-parse", "HEAD")).strip()
    return facts


def _target(directory: Path, facts: dict[str, str]) -> dict[str, object]:
    definition = json.loads(read(*BAKE, "--print", environment=facts, directory=directory))
    return cast(dict[str, object], definition["target"]["default"])


def _reference(target: dict[str, object]) -> str:
    return cast(list[str], target["tags"])[0]


def _reference_on_main(subject: Path) -> str | None:
    path = f"{MAIN}:{DEFINITION}"
    if not succeeds(*_git(subject, "cat-file", "-e", path)):
        return None
    with tempfile.TemporaryDirectory(prefix="bench-image-") as directory:
        copy = Path(directory) / DEFINITION
        copy.parent.mkdir()
        copy.write_text(read(*_git(subject, "show", path)), encoding="utf-8")
        return _reference(_target(Path(directory), {}))


def _order(reference: str) -> tuple[int, ...]:
    release = RELEASE.fullmatch(reference.rpartition(":")[2])
    if release is None:
        raise ReleaseError(f"{reference} is not a major.minor.patch release")
    return tuple(int(part) for part in release.groups())


def check(subject: Path) -> None:
    """Refuse a change to the image that keeps the release main has, or that was not tried as its upgrade."""
    reference = _reference(_target(subject, {}))
    order = _order(reference)
    if not _changed(subject, read(*_git(subject, "merge-base", MAIN, "HEAD")).strip()):
        print(f"{reference}: the image is unchanged")
        return
    current = _reference_on_main(subject)
    if current is None:
        print(f"{reference}: the first release of this definition")
        return
    if order <= _order(current):
        raise ReleaseError(
            f"the image changes, so IMAGE_TAG in {DEFINITION} must pass {current}; "
            "instrukt docs get project/erpnext-ops/procedure/upgrade-bench-image"
        )
    upgraded = cast(dict[str, str], load(UPGRADE, subject / "verification")["upgrade"])["from"]
    if upgraded.partition("@")[0] != current:
        raise ReleaseError(f"the upgrade mission starts from {upgraded}, not from the release it replaces, {current}")
    print(f"{reference}: advances {current}")


def _published(reference: str) -> dict[str, object] | None:
    """Read what the registry holds; only its own "not found" counts as absence."""
    answer = attempt("docker", "buildx", "imagetools", "inspect", reference, "--format", "{{json .}}")
    if answer.returncode == 0:
        return cast(dict[str, object], json.loads(answer.stdout))
    if answer.stderr.strip().endswith(": not found"):
        return None
    raise ReleaseError(f"the registry did not say whether {reference} exists: {answer.stderr.strip()}")


def _labels(published: dict[str, object]) -> dict[str, str]:
    image = cast(dict[str, dict[str, dict[str, str]]], published["image"])
    return image["config"]["Labels"]


def _built_from(published: dict[str, object]) -> str:
    """The commit the builder itself recorded, which no label can influence."""
    statement = json.dumps(published["provenance"])
    revisions: set[str] = set(re.findall(r'"vcs:revision": "([0-9a-f]{40})"', statement))
    if len(revisions) != 1:
        raise ReleaseError(f"the provenance names {len(revisions)} source revisions")
    return revisions.pop()


def publish(subject: Path) -> None:
    """Push the subject's image once, and verify by digest what the registry then serves."""
    facts = build_facts(subject)
    if "REVISION" not in facts:
        raise ReleaseError("the subject has changes that are not part of a commit")
    target = _target(subject, facts)
    reference = _reference(target)
    _order(reference)
    present = _published(reference)
    if present is not None:
        revision = _labels(present)["org.opencontainers.image.revision"]
        if _changed(subject, revision):
            raise ReleaseError(f"{reference} was published from {revision}, which has another image")
        print(f"{reference} is already published from {revision} with this image")
        return
    with tempfile.TemporaryDirectory(prefix="bench-image-") as directory:
        metadata = Path(directory) / "metadata.json"
        run(
            *(*BAKE, "--push", "--progress", "plain", "--metadata-file", str(metadata)),
            *("--set", "*.attest=type=provenance,mode=max"),
            environment=facts,
            directory=subject,
        )
        digest = json.loads(metadata.read_text(encoding="utf-8"))["default"]["containerimage.digest"]
    exact = f"{reference}@{digest}"
    served = _published(exact)
    if served is None:
        raise ReleaseError(f"the registry does not serve {exact}")
    labels = _labels(served)
    wrong = {name for name, value in cast(dict[str, str], target["labels"]).items() if labels.get(name) != value}
    if wrong:
        raise ReleaseError(f"{exact} carries other labels than its definition: {sorted(wrong)}")
    if _built_from(served) != facts["REVISION"]:
        raise ReleaseError(f"the provenance of {exact} names another revision than {facts['REVISION']}")
    print(f"published {exact}\n{json.dumps(labels, indent=2, sort_keys=True)}")


ACTIONS: dict[Action, Callable[[Path], None]] = {Action.CHECK: check, Action.PUBLISH: publish}


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m verification.bench_image")
    parser.add_argument("action", type=Action, choices=list(Action))
    parser.add_argument("--subject", type=Path, default=Path(__file__).parent.parent)
    options = parser.parse_args()
    try:
        ACTIONS[options.action](options.subject.resolve())
    except subprocess.CalledProcessError as error:
        print(f"error: exit status {error.returncode} from {' '.join(error.cmd)}", file=sys.stderr)
        return 1
    except ReleaseError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
