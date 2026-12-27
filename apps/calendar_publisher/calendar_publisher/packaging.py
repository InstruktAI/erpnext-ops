"""Cache-independent PEP 427 wheelhouse release builder and dependency-complete app-package.json v1 verifier."""

import ast
import base64
import hashlib
import importlib.metadata
import io
import json
import os
import platform
import re
import sys
import tarfile
import tempfile
import tomllib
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
_REQ_DIST_NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")


@dataclass(frozen=True)
class ReleaseBundleSummary:
    """Verified immutable release bundle metadata and SHA-256 digest."""

    archive_path: Path
    sha256: str
    package: str
    version: str
    manifest: Mapping[str, object]


@dataclass(frozen=True)
class _ParsedWheelMetadata:
    name: str
    normalized_name: str
    version: str
    requires_dist: tuple[str, ...]
    console_scripts: frozenset[str]


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def _parse_version_tuple(raw: str) -> tuple[int, ...]:
    parts: list[int] = []
    for segment in raw.strip().split("."):
        digits = "".join(ch for ch in segment if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts)


def _marker_env() -> dict[str, str]:
    vi = sys.version_info
    return {
        "os_name": os.name,
        "sys_platform": sys.platform,
        "platform_machine": platform.machine(),
        "platform_python_implementation": platform.python_implementation(),
        "platform_release": platform.release(),
        "platform_system": platform.system(),
        "platform_version": platform.version(),
        "python_version": f"{vi.major}.{vi.minor}",
        "python_full_version": f"{vi.major}.{vi.minor}.{vi.micro}",
        "implementation_name": sys.implementation.name,
        "implementation_version": f"{vi.major}.{vi.minor}.{vi.micro}",
        "extra": "",
    }


def _eval_marker_node(node: ast.AST, env: Mapping[str, str]) -> bool:
    if isinstance(node, ast.BoolOp):
        values = [_eval_marker_node(v, env) for v in node.values]
        if isinstance(node.op, ast.And):
            return all(values)
        if isinstance(node.op, ast.Or):
            return any(values)
        return True
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
        left_node = node.left
        right_node = node.comparators[0]
        is_version = (isinstance(left_node, ast.Name) and "version" in left_node.id) or (
            isinstance(right_node, ast.Name) and "version" in right_node.id
        )

        def _resolve(item: ast.AST) -> str | None:
            if isinstance(item, ast.Name):
                return env.get(item.id)
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                return item.value
            return None

        lhs = _resolve(left_node)
        rhs = _resolve(right_node)
        if lhs is None or rhs is None:
            return True
        op = node.ops[0]
        if is_version and not isinstance(op, (ast.In, ast.NotIn)):
            lv = _parse_version_tuple(lhs)
            rv = _parse_version_tuple(rhs)
            if isinstance(op, ast.Eq):
                return lv == rv
            if isinstance(op, ast.NotEq):
                return lv != rv
            if isinstance(op, ast.Lt):
                return lv < rv
            if isinstance(op, ast.LtE):
                return lv <= rv
            if isinstance(op, ast.Gt):
                return lv > rv
            if isinstance(op, ast.GtE):
                return lv >= rv
            return True
        if isinstance(op, ast.Eq):
            return lhs == rhs
        if isinstance(op, ast.NotEq):
            return lhs != rhs
        if isinstance(op, ast.Lt):
            return lhs < rhs
        if isinstance(op, ast.LtE):
            return lhs <= rhs
        if isinstance(op, ast.Gt):
            return lhs > rhs
        if isinstance(op, ast.GtE):
            return lhs >= rhs
        if isinstance(op, ast.In):
            return lhs in rhs
        if isinstance(op, ast.NotIn):
            return lhs not in rhs
    return True


def _marker_applies(marker: str) -> bool:
    """Safely evaluate a PEP 508 environment marker against the current Python environment (with no extras)."""
    cleaned = marker.strip()
    if not cleaned:
        return True
    try:
        parsed = ast.parse(cleaned, mode="eval")
    except SyntaxError:
        return True
    return _eval_marker_node(parsed.body, _marker_env())


def _parse_required_dist_name(spec: str) -> str | None:
    """Return normalized distribution name for applicable runtime Requires-Dist entries (skipping extras)."""
    head, _, marker = spec.partition(";")
    if marker and not _marker_applies(marker):
        return None
    match = _REQ_DIST_NAME_RE.match(head.strip())
    if not match:
        return None
    return _normalize_dist_name(match.group(1))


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


def _parse_wheel_metadata(wheel_bytes: bytes, *, filename: str) -> _ParsedWheelMetadata:
    try:
        with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as zf:
            names = zf.namelist()
            metadata_paths = [n for n in names if n.endswith(".dist-info/METADATA")]
            if len(metadata_paths) != 1:
                raise ConfigValidationError(f"wheel '{filename}' lacks a single .dist-info/METADATA file")
            meta_text = zf.read(metadata_paths[0]).decode("utf-8")
            ep_paths = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
            ep_text = zf.read(ep_paths[0]).decode("utf-8") if ep_paths else ""
    except (zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise ConfigValidationError(f"wheel '{filename}' is corrupt: {exc}") from exc

    pkg_name = ""
    pkg_version = ""
    requires_dist: list[str] = []
    for line in meta_text.splitlines():
        if line.startswith("Name: "):
            pkg_name = line.removeprefix("Name: ").strip()
        elif line.startswith("Version: "):
            pkg_version = line.removeprefix("Version: ").strip()
        elif line.startswith("Requires-Dist: "):
            req_name = _parse_required_dist_name(line.removeprefix("Requires-Dist: ").strip())
            if req_name is not None:
                requires_dist.append(req_name)
    if not pkg_name or not pkg_version:
        raise ConfigValidationError(f"wheel '{filename}' METADATA lacks Name or Version")

    console_scripts: set[str] = set()
    in_console = False
    for raw_line in ep_text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_console = stripped == "[console_scripts]"
            continue
        if in_console and "=" in stripped:
            console_scripts.add(stripped.split("=", 1)[0].strip())

    return _ParsedWheelMetadata(
        name=pkg_name,
        normalized_name=_normalize_dist_name(pkg_name),
        version=pkg_version,
        requires_dist=tuple(sorted(set(requires_dist))),
        console_scripts=frozenset(console_scripts),
    )


def build_package_wheel(package_source_dir: Path, out_dir: Path) -> Path:
    """Build a deterministic PEP 427 pure-Python wheel directly from pyproject.toml without external cache."""
    pyproject_path = package_source_dir / "pyproject.toml"
    raw = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = raw.get("project")
    if not isinstance(project, Mapping):
        raise ConfigValidationError("pyproject.toml missing [project] table")
    pkg_name = str(project["name"]).strip()
    pkg_version = str(project["version"]).strip()
    description = str(project.get("description") or "").strip()
    requires_python = str(project.get("requires-python") or ">=3.12").strip()
    dependencies = [str(dep).strip() for dep in project.get("dependencies", [])]
    scripts = project.get("scripts", {})
    module_name = str(raw.get("tool", {}).get("flit", {}).get("module", {}).get("name") or pkg_name.replace("-", "_"))
    module_dir = package_source_dir / module_name
    if not module_dir.is_dir():
        raise ConfigValidationError(f"package module directory not found: {module_dir}")

    dist_norm = re.sub(r"[-_.]+", "_", pkg_name)
    dist_info = f"{dist_norm}-{pkg_version}.dist-info"
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_path = out_dir / f"{dist_norm}-{pkg_version}-py3-none-any.whl"

    metadata_lines = [
        "Metadata-Version: 2.1",
        f"Name: {pkg_name}",
        f"Version: {pkg_version}",
        f"Summary: {description}",
        f"Requires-Python: {requires_python}",
        *[f"Requires-Dist: {dep}" for dep in dependencies],
    ]
    metadata_bytes = ("\n".join(metadata_lines) + "\n").encode("utf-8")
    wheel_meta_bytes = (
        b"Wheel-Version: 1.0\nGenerator: calendar-publisher-packaging\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )

    ep_lines = ["[console_scripts]"]
    if isinstance(scripts, Mapping):
        for script_name, target in sorted(scripts.items()):
            ep_lines.append(f"{script_name} = {target}")
    ep_bytes = ("\n".join(ep_lines) + "\n").encode("utf-8")

    entries: list[tuple[str, bytes]] = []
    for py_file in sorted(module_dir.rglob("*.py")):
        rel = py_file.relative_to(package_source_dir).as_posix()
        entries.append((rel, py_file.read_bytes()))
    entries.extend(
        [
            (f"{dist_info}/METADATA", metadata_bytes),
            (f"{dist_info}/WHEEL", wheel_meta_bytes),
            (f"{dist_info}/entry_points.txt", ep_bytes),
        ]
    )

    record_lines: list[str] = []
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, payload in entries:
            info = zipfile.ZipInfo(filename=arcname, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, payload)
            digest_b64 = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).decode("ascii").rstrip("=")
            record_lines.append(f"{arcname},sha256={digest_b64},{len(payload)}")
        record_name = f"{dist_info}/RECORD"
        record_lines.append(f"{record_name},,")
        rec_info = zipfile.ZipInfo(filename=record_name, date_time=(1980, 1, 1, 0, 0, 0))
        rec_info.compress_type = zipfile.ZIP_DEFLATED
        rec_info.external_attr = 0o644 << 16
        zf.writestr(rec_info, ("\n".join(record_lines) + "\n").encode("utf-8"))
    return wheel_path


def resolve_runtime_dependency_closure(package_source_dir: Path) -> tuple[str, ...]:
    """Walk the transitive runtime dependency closure declared in pyproject.toml using installed metadata."""
    pyproject_path = package_source_dir / "pyproject.toml"
    raw = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = raw.get("project", {})
    direct = [str(dep).strip() for dep in project.get("dependencies", [])]

    visited: set[str] = set()
    queue: list[str] = []
    for dep in direct:
        parsed = _parse_required_dist_name(dep)
        if parsed is not None:
            queue.append(parsed)

    while queue:
        current = queue.pop(0)
        if current in visited:
            continue
        visited.add(current)
        dist = importlib.metadata.distribution(current)
        for req in dist.requires or []:
            child = _parse_required_dist_name(req)
            if child is not None and child not in visited:
                queue.append(child)
    return tuple(sorted(visited))


def pack_installed_dependency_wheels(
    out_dir: Path,
    *,
    dist_names: Sequence[str],
) -> tuple[Path, ...]:
    """Repack installed pinned distributions from the active environment into deterministic PEP 427 wheels."""
    out_dir.mkdir(parents=True, exist_ok=True)
    wheels: list[Path] = []
    for dist_name in sorted(set(dist_names)):
        dist = importlib.metadata.distribution(dist_name)
        wheel_text = dist.read_text("WHEEL") or ""
        tags = [line.removeprefix("Tag:").strip() for line in wheel_text.splitlines() if line.startswith("Tag:")]
        tag = next((t for t in tags if "py3" in t or "cp3" in t), tags[0] if tags else "py3-none-any")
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
        parsed = _parse_wheel_metadata(data, filename=wheel.name)
        digest = sha256_bytes(data)
        req_lines.append(f"{parsed.name}=={parsed.version} --hash=sha256:{digest}")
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


def build_wheelhouse_release(
    *,
    package_source_dir: Path,
    output_archive: Path,
    extra_wheels: Sequence[Path] = (),
    include_installed_dependencies: bool = True,
    version: str = PACKAGE_VERSION,
) -> ReleaseBundleSummary:
    """Build the primary wheel cleanly from pyproject.toml and package it with its dependency wheelhouse."""
    with tempfile.TemporaryDirectory(prefix="calendar-publisher-wheel-") as tmp:
        tmp_path = Path(tmp)
        primary_wheel = build_package_wheel(package_source_dir, tmp_path / "primary")
        dep_wheels: tuple[Path, ...] = ()
        if not extra_wheels and include_installed_dependencies:
            closure = resolve_runtime_dependency_closure(package_source_dir)
            dep_wheels = pack_installed_dependency_wheels(tmp_path / "deps", dist_names=closure)
        return build_release_bundle(
            output_archive=output_archive,
            wheels=(primary_wheel, *dep_wheels, *extra_wheels),
            version=version,
        )


def verify_release_bundle(archive_path: Path, *, expected_sha256: str) -> ReleaseBundleSummary:
    """Verify SHA-256 digest, archive safety, app-package.json v1, primary version/entrypoint, hashes, and complete transitive dependencies."""
    if not _SHA256_HEX_RE.match(expected_sha256):
        raise ConfigValidationError("expected_sha256 must be a 64-character lowercase hex digest")
    if not archive_path.is_file():
        raise ConfigValidationError("release archive file does not exist")
    actual = sha256_file(archive_path)
    if actual != expected_sha256:
        raise ConfigValidationError("release archive SHA-256 digest mismatch")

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
    validate_manifest(parsed_manifest)

    runtime = parsed_manifest["runtime"]
    if isinstance(runtime, Mapping) and runtime.get("kind") == "python-wheelhouse":
        req_name = str(runtime["requirements"])
        wheels_dir = str(runtime["wheels_dir"]).rstrip("/")
        entrypoint_script = Path(str(runtime["entrypoint"])).name
        if req_name not in files:
            raise ConfigValidationError(f"release archive missing declared requirements file '{req_name}'")
        wheel_members = {k: v for k, v in files.items() if k.startswith(f"{wheels_dir}/") and k.endswith(".whl")}
        if not wheel_members:
            raise ConfigValidationError(f"release archive contains no wheels under '{wheels_dir}/'")

        wheel_hashes: dict[str, _ParsedWheelMetadata] = {}
        wheels_by_dist: dict[str, _ParsedWheelMetadata] = {}
        for name, payload in wheel_members.items():
            parsed = _parse_wheel_metadata(payload, filename=name)
            digest = sha256_bytes(payload)
            wheel_hashes[digest] = parsed
            wheels_by_dist[parsed.normalized_name] = parsed

        expected_pkg = _normalize_dist_name(str(parsed_manifest["package"]))
        expected_version = str(parsed_manifest["version"])
        primary = wheels_by_dist.get(expected_pkg)
        if primary is None:
            raise ConfigValidationError(f"release archive missing primary wheel for '{expected_pkg}'")
        if primary.version != expected_version:
            raise ConfigValidationError(
                f"primary wheel version '{primary.version}' does not match manifest version '{expected_version}'"
            )
        if entrypoint_script not in primary.console_scripts:
            raise ConfigValidationError(
                f"primary wheel entry_points.txt does not expose declared entrypoint '{entrypoint_script}'"
            )

        req_lines = [
            line.strip()
            for line in files[req_name].decode("utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if not req_lines:
            raise ConfigValidationError("requirements.txt must not be empty")
        req_covered_dists: set[str] = set()
        for line in req_lines:
            hashes = _REQ_HASH_RE.findall(line)
            if not hashes:
                raise ConfigValidationError(f"requirements.txt line missing --hash=sha256: {line}")
            for h in hashes:
                matched_wheel = wheel_hashes.get(h)
                if matched_wheel is None:
                    raise ConfigValidationError(f"requirements.txt hash {h} does not match any packaged wheel")
                req_covered_dists.add(matched_wheel.normalized_name)

        # Verify complete transitive runtime dependency closure is packaged AND hash-pinned.
        missing_deps: set[str] = set()
        for wheel_meta in wheels_by_dist.values():
            for dep in wheel_meta.requires_dist:
                if dep not in wheels_by_dist or dep not in req_covered_dists:
                    missing_deps.add(dep)
        if missing_deps:
            raise ConfigValidationError(
                f"release wheelhouse is incomplete; missing required dependencies: {', '.join(sorted(missing_deps))}"
            )

    return ReleaseBundleSummary(
        archive_path=archive_path,
        sha256=actual,
        package=str(parsed_manifest["package"]),
        version=str(parsed_manifest["version"]),
        manifest=parsed_manifest,
    )
