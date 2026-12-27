"""Immutable wheelhouse release bundle (.tar.gz) builder and SHA-256 + hash-verified app-package.json v1 verifier."""

import hashlib
import importlib.metadata
import io
import json
import re
import subprocess
import tarfile
import tempfile
import zipfile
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
_REQ_HASH_RE = re.compile(r"--hash=sha256:([0-9a-f]{64})")


@dataclass(frozen=True)
class ReleaseBundleSummary:
    """Verified immutable release bundle metadata and SHA-256 digest."""

    archive_path: Path
    sha256: str
    package: str
    version: str
    manifest: Mapping[str, object]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def _parse_wheel_name_version(wheel_bytes: bytes, *, filename: str) -> tuple[str, str]:
    try:
        with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as zf:
            names = zf.namelist()
            metadata_paths = [n for n in names if n.endswith(".dist-info/METADATA")]
            if len(metadata_paths) != 1:
                raise ConfigValidationError(f"wheel '{filename}' lacks a single .dist-info/METADATA file")
            meta_text = zf.read(metadata_paths[0]).decode("utf-8")
    except (zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise ConfigValidationError(f"wheel '{filename}' is corrupt: {exc}") from exc

    pkg_name = ""
    pkg_version = ""
    for line in meta_text.splitlines():
        if line.startswith("Name: "):
            pkg_name = line.removeprefix("Name: ").strip()
        elif line.startswith("Version: "):
            pkg_version = line.removeprefix("Version: ").strip()
        if pkg_name and pkg_version:
            break
    if not pkg_name or not pkg_version:
        raise ConfigValidationError(f"wheel '{filename}' METADATA lacks Name or Version")
    return pkg_name, pkg_version


def build_release_bundle(
    *,
    output_archive: Path,
    wheels: Sequence[Path],
    version: str = PACKAGE_VERSION,
) -> ReleaseBundleSummary:
    """Create a deterministic, hash-verified .tar.gz wheelhouse release archive."""
    if not wheels:
        raise ConfigValidationError("release bundle requires at least one wheel")
    manifest = build_default_manifest(version=version)
    validate_manifest(manifest)

    req_lines: list[str] = []
    wheel_payloads: list[tuple[str, bytes]] = []
    for wheel in sorted(wheels, key=lambda p: p.name):
        data = wheel.read_bytes()
        pkg_name, pkg_ver = _parse_wheel_name_version(data, filename=wheel.name)
        digest = sha256_bytes(data)
        req_lines.append(f"{pkg_name}=={pkg_ver} --hash=sha256:{digest}")
        wheel_payloads.append((f"wheels/{wheel.name}", data))

    output_archive.parent.mkdir(parents=True, exist_ok=True)
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")
    req_bytes = ("\n".join(req_lines) + "\n").encode("utf-8")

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
        for arcname, data in wheel_payloads:
            _add_bytes(arcname, data)

    digest = sha256_file(output_archive)
    return ReleaseBundleSummary(
        archive_path=output_archive,
        sha256=digest,
        package=str(manifest["package"]),
        version=version,
        manifest=manifest,
    )


_RUNTIME_DEPENDENCY_DISTS = (
    "certifi",
    "cffi",
    "charset-normalizer",
    "cryptography",
    "idna",
    "pycparser",
    "requests",
    "tenacity",
    "urllib3",
)


def pack_installed_dependency_wheels(
    out_dir: Path,
    *,
    dist_names: Sequence[str] = _RUNTIME_DEPENDENCY_DISTS,
) -> tuple[Path, ...]:
    """Repack installed pinned binary distributions from the active environment into deterministic PEP 427 wheels."""
    out_dir.mkdir(parents=True, exist_ok=True)
    wheels: list[Path] = []
    for dist_name in sorted(dist_names):
        dist = importlib.metadata.distribution(dist_name)
        wheel_text = dist.read_text("WHEEL") or ""
        tags = [line.removeprefix("Tag:").strip() for line in wheel_text.splitlines() if line.startswith("Tag:")]
        tag = tags[0] if tags else "py3-none-any"
        norm_name = re.sub(r"[-_.]+", "_", dist.metadata["Name"]).strip("_")
        wheel_filename = f"{norm_name}-{dist.version}-{tag}.whl"
        wheel_path = out_dir / wheel_filename
        files = dist.files or []
        with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_file in sorted(files, key=lambda p: p.as_posix()):
                abs_path = Path(str(dist.locate_file(rel_file)))
                if not abs_path.is_file():
                    continue
                arcname = rel_file.as_posix()
                if arcname.startswith(("..", "/")):
                    continue
                info = zipfile.ZipInfo(filename=arcname, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (abs_path.stat().st_mode & 0xFFFF) << 16
                zf.writestr(info, abs_path.read_bytes())
        wheels.append(wheel_path)
    return tuple(wheels)


def build_wheelhouse_release(
    *,
    package_source_dir: Path,
    output_archive: Path,
    extra_wheels: Sequence[Path] = (),
    include_installed_dependencies: bool = False,
    version: str = PACKAGE_VERSION,
) -> ReleaseBundleSummary:
    """Build the real calendar_publisher wheel using `uv build --wheel` and package it into a verified .tar.gz."""
    with tempfile.TemporaryDirectory(prefix="calendar-publisher-wheel-") as tmp:
        wheels_out = Path(tmp) / "wheels"
        # `uv build --wheel` has no Python library API; invoke explicitly without shell interpolation.
        subprocess.run(
            ["uv", "build", "--wheel", "--offline", str(package_source_dir), "--out-dir", str(wheels_out)],
            check=True,
            capture_output=True,
            text=True,
        )
        built_wheels = sorted(wheels_out.glob("*.whl"))
        if len(built_wheels) != 1:
            raise ConfigValidationError(f"expected 1 built wheel from {package_source_dir}, got {len(built_wheels)}")
        dep_wheels = (
            pack_installed_dependency_wheels(Path(tmp) / "dep-wheels") if include_installed_dependencies else ()
        )
        return build_release_bundle(
            output_archive=output_archive,
            wheels=(*built_wheels, *dep_wheels, *extra_wheels),
            version=version,
        )


def verify_release_bundle(archive_path: Path, *, expected_sha256: str) -> ReleaseBundleSummary:
    """Verify SHA-256 digest, safe archive members, app-package.json v1, wheel metadata, and every requirement hash."""
    if not _SHA256_HEX_RE.match(expected_sha256):
        raise ConfigValidationError("expected_sha256 must be a 64-character lowercase hex digest")
    if not archive_path.is_file():
        raise ConfigValidationError("release archive file does not exist")
    actual = sha256_file(archive_path)
    if actual != expected_sha256:
        raise ConfigValidationError("release archive SHA-256 digest mismatch")

    manifest_raw: Mapping[str, object] | None = None
    files: dict[str, bytes] = {}
    try:
        with tarfile.open(archive_path, mode="r:gz") as tar:
            for member in tar.getmembers():
                _validate_archive_member_path(member.name)
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise ConfigValidationError(f"archive member has forbidden special file type: {member.name}")
                if not (member.isfile() or member.isdir()):
                    raise ConfigValidationError(f"archive member is not a regular file or directory: {member.name}")
                if member.isfile():
                    extracted = tar.extractfile(member)
                    if extracted is None:
                        raise ConfigValidationError(f"archive member could not be read: {member.name}")
                    files[member.name] = extracted.read()
    except (tarfile.TarError, ValueError, OSError) as exc:
        raise ConfigValidationError(f"corrupt release archive: {exc}") from exc

    if APP_PACKAGE_FILENAME not in files:
        raise ConfigValidationError("release archive is missing root app-package.json")
    try:
        parsed_manifest: object = json.loads(files[APP_PACKAGE_FILENAME].decode("utf-8"))
    except ValueError as exc:
        raise ConfigValidationError("app-package.json is not valid JSON") from exc
    if not isinstance(parsed_manifest, Mapping):
        raise ConfigValidationError("app-package.json must be a JSON object")
    manifest_raw = parsed_manifest
    validate_manifest(manifest_raw)

    runtime = manifest_raw["runtime"]
    if isinstance(runtime, Mapping) and runtime.get("kind") == "python-wheelhouse":
        req_name = str(runtime["requirements"])
        wheels_dir = str(runtime["wheels_dir"]).rstrip("/")
        if req_name not in files:
            raise ConfigValidationError(f"release archive missing declared requirements file '{req_name}'")
        wheel_hashes: set[str] = set()
        has_primary_entrypoint = False
        for name, data in files.items():
            if name.startswith(f"{wheels_dir}/") and name.endswith(".whl"):
                pkg_name, _ = _parse_wheel_name_version(data, filename=name)
                wheel_hashes.add(sha256_bytes(data))
                if pkg_name == manifest_raw["package"]:
                    with zipfile.ZipFile(io.BytesIO(data)) as zf:
                        ep_files = [n for n in zf.namelist() if n.endswith(".dist-info/entry_points.txt")]
                        if ep_files and str(manifest_raw["package"]) in zf.read(ep_files[0]).decode("utf-8"):
                            has_primary_entrypoint = True
        if not wheel_hashes:
            raise ConfigValidationError(f"release archive contains no wheel files under '{wheels_dir}/'")
        if not has_primary_entrypoint:
            raise ConfigValidationError("release archive primary wheel lacks declared console entrypoint")
        req_text = files[req_name].decode("utf-8")
        req_lines = [
            line.strip() for line in req_text.splitlines() if line.strip() and not line.strip().startswith("#")
        ]
        if not req_lines:
            raise ConfigValidationError("requirements file is empty")
        for line in req_lines:
            hashes = _REQ_HASH_RE.findall(line)
            if not hashes:
                raise ConfigValidationError(f"requirement line lacks --hash=sha256: {line}")
            if not any(h in wheel_hashes for h in hashes):
                raise ConfigValidationError("requirement hash does not match any wheel packaged in archive")

    return ReleaseBundleSummary(
        archive_path=archive_path,
        sha256=actual,
        package=str(manifest_raw["package"]),
        version=str(manifest_raw["version"]),
        manifest=manifest_raw,
    )
