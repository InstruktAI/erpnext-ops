"""Build the two images of a slot from the candidate, tagged by the content that defines them."""

import hashlib
import platform
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from verification import bench_image
from verification.command import read, run_quietly, succeeds

DOCKERFILE = Path(__file__).parent / "Dockerfile.verify"
IGNORED_DIRECTORIES = {"__pycache__"}


@dataclass(frozen=True)
class Images:
    bench: str
    driver: str


def _files(*roots: Path) -> Iterator[tuple[str, Path]]:
    for root in roots:
        if root.is_file():
            yield root.name, root
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and not IGNORED_DIRECTORIES.intersection(path.parts):
                yield f"{root.name}/{path.relative_to(root)}", path


def content_hash(*roots: Path) -> str:
    """Hash the names and bytes of the files that go into an image, for this machine's architecture."""
    digest = hashlib.sha256(platform.machine().encode())
    for name, path in _files(*roots):
        content = path.read_bytes()
        digest.update(f"\0{name}\0{len(content)}\0".encode())
        digest.update(content)
    return digest.hexdigest()[:16]


def _present(tag: str) -> bool:
    return succeeds("docker", "image", "inspect", tag)


def _report(tag: str) -> str:
    print(f"{tag} is image {read('docker', 'image', 'inspect', '--format', '{{.Id}}', tag).strip()}", flush=True)
    return tag


def build_bench(subject: Path) -> str:
    """Build the candidate's own bench image from the definition its publisher uses."""
    tag = f"erpnext-ops-bench:{content_hash(*(subject / part for part in bench_image.INPUTS))}"
    if not _present(tag):
        run_quietly(
            *(*bench_image.BAKE, "--load", "--progress", "plain", "--set", f"*.tags={tag}"),
            environment=bench_image.build_facts(subject),
            directory=subject,
        )
    return _report(tag)


def build_driver(subject: Path) -> str:
    """Build the image missions act from, with the packages the candidate locks."""
    digest = content_hash(DOCKERFILE, subject / "pyproject.toml", subject / "uv.lock")
    tag = f"erpnext-ops-verify:{digest}"
    if not _present(tag):
        run_quietly(
            *("docker", "buildx", "build", "--load", "--progress", "plain", "--tag", tag),
            *("--file", str(DOCKERFILE), str(subject)),
        )
    return _report(tag)


def build(subject: Path) -> Images:
    return Images(bench=build_bench(subject), driver=build_driver(subject))
