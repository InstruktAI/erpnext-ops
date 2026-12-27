"""Build the two images of a slot from the candidate, tagged by the content that defines them."""

import hashlib
import platform
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from verification.command import read, run_quietly, succeeds

DOCKERFILE = Path(__file__).parent / "Dockerfile.verify"
FRAPPE_DOCKER = "https://github.com/frappe/frappe_docker.git"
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


def _pins(path: Path) -> dict[str, str]:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    return dict(line.split("=", 1) for line in lines)


def _build(tag: str, *arguments: str) -> str:
    if not succeeds("docker", "image", "inspect", tag):
        run_quietly("docker", "buildx", "build", "--load", "--progress", "plain", "--tag", tag, *arguments)
    print(f"{tag} is image {read('docker', 'image', 'inspect', '--format', '{{.Id}}', tag).strip()}", flush=True)
    return tag


def build_bench(subject: Path) -> str:
    """Build the candidate's own bench image, the way its image workflow does."""
    image, blueprint = subject / "image", subject / "apps" / "site_blueprint"
    digest = content_hash(image, blueprint)
    pins = _pins(image / "image.env")
    return _build(
        f"erpnext-ops-bench:{digest}",
        *("--file", str(image / "Containerfile")),
        *("--build-context", f"site_blueprint={blueprint}"),
        *("--build-context", f"image_scripts={image}"),
        *("--build-arg", f"FRAPPE_BRANCH={pins['FRAPPE_VERSION']}"),
        *("--build-arg", f"BUILD_TAG={pins['BUILD_TAG']}"),
        *("--build-arg", f"BASE_TAG={pins['BASE_TAG']}"),
        # The application list arrives as a build secret, whose content BuildKit leaves out of its cache key.
        *("--build-arg", f"CACHE_BUST={digest}"),
        *("--secret", f"id=apps_json,src={image / 'apps.json'}"),
        f"{FRAPPE_DOCKER}#{pins['FRAPPE_DOCKER_SHA']}",
    )


def build_driver(subject: Path) -> str:
    """Build the image missions act from, with the packages the candidate locks."""
    digest = content_hash(DOCKERFILE, subject / "pyproject.toml", subject / "uv.lock")
    return _build(f"erpnext-ops-verify:{digest}", "--file", str(DOCKERFILE), str(subject))


def build(subject: Path) -> Images:
    return Images(bench=build_bench(subject), driver=build_driver(subject))
