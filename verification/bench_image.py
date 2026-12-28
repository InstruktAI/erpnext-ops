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
REVISION_LABEL = "org.opencontainers.image.revision"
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
    if current is not None and order <= _order(current):
        raise ReleaseError(
            f"the image changes, so IMAGE_TAG in {DEFINITION} must pass {current}; "
            "instrukt docs get project/erpnext-ops/procedure/upgrade-bench-image"
        )
    upgraded = cast(dict[str, str], load(UPGRADE, subject / "verification")["upgrade"])["from"]
    # Docker follows the digest and ignores the tag beside it, so both have to be right.
    # Before the first numbered release main has none to name, so only the digest can be compared.
    replaced = _exact(current or upgraded.partition("@")[0])
    if upgraded != replaced:
        raise ReleaseError(f"the upgrade mission starts from {upgraded}, not from the release it replaces, {replaced}")
    print(f"{reference}: advances {replaced}")


def _published(reference: str) -> bool:
    """Whether the registry has it; only the registry's own "not found" counts as absence."""
    answer = attempt("docker", "buildx", "imagetools", "inspect", reference)
    if answer.returncode == 0:
        return True
    if answer.stderr.strip().endswith(": not found"):
        return False
    raise ReleaseError(f"the registry did not say whether {reference} exists: {answer.stderr.strip()}")


def _served(reference: str, part: str) -> dict[str, object]:
    # The whole description leaves the provenance out, so each part is asked for by name.
    answer = read("docker", "buildx", "imagetools", "inspect", reference, "--format", f"{{{{json .{part}}}}}")
    return cast(dict[str, object], json.loads(answer))


def _exact(reference: str) -> str:
    """The reference with the digest the registry serves for it now."""
    return f"{reference}@{_served(reference, 'Manifest')['digest']}"


def _labels(reference: str) -> dict[str, str]:
    return cast(dict[str, dict[str, dict[str, str]]], _served(reference, "Image"))["config"]["Labels"]


def _verify(reference: str, expected: dict[str, str]) -> None:
    """Compare what the registry serves with the definition, and the revision with the one the builder recorded."""
    labels = _labels(reference)
    wrong = {name for name, value in expected.items() if labels.get(name) != value}
    if wrong:
        raise ReleaseError(f"{reference} carries other labels than its definition: {sorted(wrong)}")
    statement = json.dumps(_served(reference, "Provenance"))
    built_from: set[str] = set(re.findall(r'"vcs:revision": "([0-9a-f]{40})"', statement))
    if built_from != {expected[REVISION_LABEL]}:
        raise ReleaseError(f"the provenance of {reference} names {sorted(built_from)}, not {expected[REVISION_LABEL]}")
    print(json.dumps(labels, indent=2, sort_keys=True))


def publish(subject: Path) -> None:
    """Push the subject's image once, and verify what the registry then serves."""
    facts = build_facts(subject)
    if "REVISION" not in facts:
        raise ReleaseError("the subject has changes that are not part of a commit")
    target = _target(subject, facts)
    expected = cast(dict[str, str], target["labels"])
    reference = _reference(target)
    _order(reference)
    if _published(reference):
        exact = _exact(reference)
        revision = _labels(exact)[REVISION_LABEL]
        if _changed(subject, revision):
            raise ReleaseError(f"{reference} was published from {revision}, which has another image")
        _verify(exact, {**expected, REVISION_LABEL: revision})
        print(f"{exact} is already published from {revision} with this image")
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
    _verify(exact, expected)
    print(f"published {exact}")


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
