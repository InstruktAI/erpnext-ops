"""Immutable release bundle (.tar.gz) builder and SHA-256 + app-package.json v1 verifier."""

import hashlib
import io
import json
import re
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from calendar_publisher.models import (
    APP_PACKAGE_SCHEMA_VERSION,
    CREDENTIAL_SLOT_ERP_API_TOKEN,
    CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT,
    CREDENTIAL_SLOT_OWNERSHIP_KEY,
    MIN_ROLLBACK_STATE_VERSION,
    PACKAGE_NAME,
    PACKAGE_VERSION,
    STATE_SCHEMA_VERSION,
    ConfigValidationError,
)

APP_PACKAGE_FILENAME = "app-package.json"
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_PACKAGE_SLUG_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_SLOT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_ALLOWED_COMMANDS = frozenset({"check", "preview", "run", "migrate", "cleanup"})


@dataclass(frozen=True)
class ReleaseBundleSummary:
    """Verified immutable release bundle metadata and SHA-256 digest."""

    archive_path: Path
    sha256: str
    package: str
    version: str
    manifest: Mapping[str, object]


def sha256_file(path: Path) -> str:
    """Return the lowercase 64-hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def build_default_manifest(*, version: str = PACKAGE_VERSION) -> dict[str, object]:
    """Construct the schema_version=1 app-package.json manifest matching the guest hosting contract."""
    return {
        "schema_version": APP_PACKAGE_SCHEMA_VERSION,
        "package": PACKAGE_NAME,
        "version": version,
        "runtime": {
            "kind": "python-wheelhouse",
            "python_min": "3.12",
            "requirements": "requirements.txt",
            "wheels_dir": "wheels",
            "entrypoint": f"bin/{PACKAGE_NAME}",
        },
        "state_schema_version": STATE_SCHEMA_VERSION,
        "min_rollback_state_version": MIN_ROLLBACK_STATE_VERSION,
        "commands": ["check", "preview", "run", "migrate", "cleanup"],
        "credentials": [
            {"name": CREDENTIAL_SLOT_ERP_API_TOKEN, "required": True, "renewable": False},
            {"name": CREDENTIAL_SLOT_GOOGLE_OAUTH_GRANT, "required": True, "renewable": True},
            {"name": CREDENTIAL_SLOT_OWNERSHIP_KEY, "required": True, "renewable": False},
        ],
    }


def validate_manifest(raw: Mapping[str, object]) -> None:
    """Validate an app-package.json manifest strictly against guest application contract v1."""
    if raw.get("schema_version") != APP_PACKAGE_SCHEMA_VERSION:
        raise ConfigValidationError(f"unsupported app-package.json schema_version: {raw.get('schema_version')!r}")
    package = raw.get("package")
    if not isinstance(package, str) or not _PACKAGE_SLUG_RE.match(package):
        raise ConfigValidationError("app-package.json 'package' must be a valid lowercase slug")
    version = raw.get("version")
    if not isinstance(version, str) or not _SEMVER_RE.match(version):
        raise ConfigValidationError("app-package.json 'version' must be a valid SemVer string")

    runtime = raw.get("runtime")
    if not isinstance(runtime, Mapping):
        raise ConfigValidationError("app-package.json 'runtime' must be an object")
    kind = runtime.get("kind")
    if kind == "python-wheelhouse":
        for field_name in ("python_min", "requirements", "wheels_dir", "entrypoint"):
            val = runtime.get(field_name)
            if not isinstance(val, str) or not val.strip():
                raise ConfigValidationError(f"app-package.json runtime.{field_name} must be a non-empty string")
    elif kind == "executable":
        val = runtime.get("entrypoint")
        if not isinstance(val, str) or not val.strip():
            raise ConfigValidationError("app-package.json runtime.entrypoint must be a non-empty string")
    else:
        raise ConfigValidationError(f"unsupported app-package.json runtime.kind: {kind!r}")

    state_ver = raw.get("state_schema_version")
    min_roll = raw.get("min_rollback_state_version")
    if (
        not isinstance(state_ver, int)
        or isinstance(state_ver, bool)
        or state_ver < 1
        or not isinstance(min_roll, int)
        or isinstance(min_roll, bool)
        or min_roll < 1
        or min_roll > state_ver
    ):
        raise ConfigValidationError("invalid state_schema_version / min_rollback_state_version")

    commands = raw.get("commands")
    if not isinstance(commands, list) or not all(isinstance(c, str) for c in commands):
        raise ConfigValidationError("app-package.json 'commands' must be a list of strings")
    cmd_set = set(commands)
    if not {"check", "run"}.issubset(cmd_set) or not cmd_set.issubset(_ALLOWED_COMMANDS):
        raise ConfigValidationError("app-package.json 'commands' must include check & run and only supported commands")

    creds = raw.get("credentials")
    if not isinstance(creds, list):
        raise ConfigValidationError("app-package.json 'credentials' must be a list")
    for slot in creds:
        if not isinstance(slot, Mapping):
            raise ConfigValidationError("credential slot entry must be an object")
        name = slot.get("name")
        if not isinstance(name, str) or not _SLOT_NAME_RE.match(name):
            raise ConfigValidationError(f"invalid credential slot name: {name!r}")
        if not isinstance(slot.get("required"), bool) or not isinstance(slot.get("renewable"), bool):
            raise ConfigValidationError("credential slot 'required' and 'renewable' must be booleans")


def _validate_archive_member_path(name: str) -> None:
    if name.startswith(("/", "\\")):
        raise ConfigValidationError(f"archive member uses absolute path: {name}")
    parts = Path(name).parts
    if any(part == ".." for part in parts):
        raise ConfigValidationError(f"archive member contains parent traversal: {name}")


def build_release_bundle(
    *,
    output_archive: Path,
    wheels: Sequence[Path],
    requirements_lines: Sequence[str],
    version: str = PACKAGE_VERSION,
) -> ReleaseBundleSummary:
    """Create a deterministic, integrity-verifiable .tar.gz wheelhouse release archive."""
    manifest = build_default_manifest(version=version)
    validate_manifest(manifest)

    output_archive.parent.mkdir(parents=True, exist_ok=True)
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")
    req_bytes = ("\n".join(requirements_lines).rstrip() + "\n").encode("utf-8")

    with tarfile.open(output_archive, mode="w:gz", compresslevel=9) as tar:

        def _add_bytes(arcname: str, data: bytes) -> None:
            info = tarfile.TarInfo(name=arcname)
            info.size = len(data)
            info.mode = 0o644
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tar.addfile(info, io.BytesIO(data))

        _add_bytes(APP_PACKAGE_FILENAME, manifest_bytes)
        _add_bytes("requirements.txt", req_bytes)
        for wheel in sorted(wheels, key=lambda p: p.name):
            data = wheel.read_bytes()
            _add_bytes(f"wheels/{wheel.name}", data)

    digest = sha256_file(output_archive)
    return ReleaseBundleSummary(
        archive_path=output_archive,
        sha256=digest,
        package=str(manifest["package"]),
        version=version,
        manifest=manifest,
    )


def verify_release_bundle(archive_path: Path, *, expected_sha256: str) -> ReleaseBundleSummary:
    """Verify SHA-256 integrity, archive member safety, and app-package.json v1 schema before extraction."""
    if not _SHA256_HEX_RE.match(expected_sha256):
        raise ConfigValidationError("expected_sha256 must be a 64-character lowercase hex digest")
    if not archive_path.is_file():
        raise ConfigValidationError("release archive file does not exist")
    actual = sha256_file(archive_path)
    if actual != expected_sha256:
        raise ConfigValidationError("release archive SHA-256 digest mismatch")

    manifest_raw: Mapping[str, object] | None = None
    member_names: set[str] = set()
    try:
        with tarfile.open(archive_path, mode="r:gz") as tar:
            for member in tar.getmembers():
                _validate_archive_member_path(member.name)
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise ConfigValidationError(f"archive member has forbidden special file type: {member.name}")
                if not (member.isfile() or member.isdir()):
                    raise ConfigValidationError(f"archive member is not a regular file or directory: {member.name}")
                member_names.add(member.name)
                if member.name == APP_PACKAGE_FILENAME:
                    extracted = tar.extractfile(member)
                    if extracted is None:
                        raise ConfigValidationError("app-package.json could not be read from archive")
                    parsed: object = json.loads(extracted.read().decode("utf-8"))
                    if not isinstance(parsed, Mapping):
                        raise ConfigValidationError("app-package.json must be a JSON object")
                    manifest_raw = parsed
    except (tarfile.TarError, ValueError, OSError) as exc:
        raise ConfigValidationError(f"corrupt release archive: {exc}") from exc

    if manifest_raw is None:
        raise ConfigValidationError("release archive is missing root app-package.json")
    validate_manifest(manifest_raw)

    runtime = manifest_raw["runtime"]
    if isinstance(runtime, Mapping) and runtime.get("kind") == "python-wheelhouse":
        req_name = str(runtime["requirements"])
        wheels_dir = str(runtime["wheels_dir"]).rstrip("/")
        if req_name not in member_names:
            raise ConfigValidationError(f"release archive missing declared requirements file '{req_name}'")
        if not any(name.startswith(f"{wheels_dir}/") and name.endswith(".whl") for name in member_names):
            raise ConfigValidationError(f"release archive contains no wheel files under '{wheels_dir}/'")

    return ReleaseBundleSummary(
        archive_path=archive_path,
        sha256=actual,
        package=str(manifest_raw["package"]),
        version=str(manifest_raw["version"]),
        manifest=manifest_raw,
    )
