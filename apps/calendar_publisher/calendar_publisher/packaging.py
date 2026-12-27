"""Conforming PEP 427 wheelhouse release builder (Flit backend) and packaging-verified app-package.json v1 checker."""

import gzip
import hashlib
import importlib.metadata
import io
import json
import re
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from flit_core.wheel import make_wheel_in
from packaging.markers import default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.tags import Tag, parse_tag, sys_tags
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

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
_REQ_HASH_OPTION_RE = re.compile(r"--hash=sha256:([0-9a-f]{64})")


@dataclass(frozen=True)
class ReleaseBundleSummary:
    """Verified immutable release bundle metadata and SHA-256 digest."""

    archive_path: Path
    sha256: str
    package: str
    version: str
    manifest: Mapping[str, object]


@dataclass(frozen=True)
class _ParsedWheel:
    filename: str
    name: str
    canonical_name: str
    version: Version
    sha256: str
    tags: frozenset[Tag]
    requires_dist: tuple[Requirement, ...]
    console_scripts: frozenset[str]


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


def _default_marker_env() -> dict[str, str]:
    return {str(k): str(v) for k, v in default_environment().items()}


def _requirement_applies(
    req: Requirement,
    *,
    env: Mapping[str, str],
    active_extras: frozenset[str],
) -> bool:
    """Evaluate a PEP 508 requirement marker strictly using packaging.markers."""
    if req.marker is None:
        return True
    if not active_extras:
        return bool(req.marker.evaluate(dict(env)))
    if req.marker.evaluate(dict(env)):
        return True
    return any(req.marker.evaluate({**env, "extra": extra}) for extra in active_extras)


def _parse_wheel(wheel_bytes: bytes, *, filename: str) -> _ParsedWheel:
    basename = Path(filename).name
    try:
        fn_name, fn_version, _, fn_tags = parse_wheel_filename(basename)
    except InvalidWheelFilename as exc:
        raise ConfigValidationError(f"invalid wheel filename '{basename}': {exc}") from exc

    try:
        with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as zf:
            names = zf.namelist()
            metadata_paths = [n for n in names if len(Path(n).parts) == 2 and n.endswith(".dist-info/METADATA")]
            if len(metadata_paths) != 1:
                raise ConfigValidationError(f"wheel '{basename}' lacks a single .dist-info/METADATA file")
            meta_text = zf.read(metadata_paths[0]).decode("utf-8")
            ep_paths = [n for n in names if len(Path(n).parts) == 2 and n.endswith(".dist-info/entry_points.txt")]
            ep_text = zf.read(ep_paths[0]).decode("utf-8") if ep_paths else ""
    except (zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise ConfigValidationError(f"wheel '{basename}' is corrupt: {exc}") from exc

    pkg_name = ""
    pkg_version_raw = ""
    requires_dist: list[Requirement] = []
    for line in meta_text.splitlines():
        if line.startswith("Name: "):
            pkg_name = line.removeprefix("Name: ").strip()
        elif line.startswith("Version: "):
            pkg_version_raw = line.removeprefix("Version: ").strip()
        elif line.startswith("Requires-Dist: "):
            spec = line.removeprefix("Requires-Dist: ").strip()
            try:
                requires_dist.append(Requirement(spec))
            except InvalidRequirement as exc:
                raise ConfigValidationError(f"wheel '{basename}' has invalid Requires-Dist '{spec}': {exc}") from exc
    if not pkg_name or not pkg_version_raw:
        raise ConfigValidationError(f"wheel '{basename}' METADATA lacks Name or Version")
    try:
        meta_version = Version(pkg_version_raw)
    except InvalidVersion as exc:
        raise ConfigValidationError(f"wheel '{basename}' has invalid Version '{pkg_version_raw}': {exc}") from exc

    meta_canon = canonicalize_name(pkg_name)
    if meta_canon != fn_name or meta_version != fn_version:
        raise ConfigValidationError(
            f"wheel '{basename}' filename ({fn_name}=={fn_version}) disagrees with METADATA ({meta_canon}=={meta_version})"
        )

    console_scripts: set[str] = set()
    in_console = False
    for raw_line in ep_text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_console = stripped == "[console_scripts]"
            continue
        if in_console and "=" in stripped:
            console_scripts.add(stripped.split("=", 1)[0].strip())

    return _ParsedWheel(
        filename=basename,
        name=pkg_name,
        canonical_name=meta_canon,
        version=meta_version,
        sha256=sha256_bytes(wheel_bytes),
        tags=frozenset(fn_tags),
        requires_dist=tuple(requires_dist),
        console_scripts=frozenset(console_scripts),
    )


def build_package_wheel(package_source_dir: Path, out_dir: Path) -> Path:
    """Build the primary PEP 427 wheel cleanly using the declared Flit build backend (`flit_core`)."""
    pyproject_path = package_source_dir / "pyproject.toml"
    if not pyproject_path.is_file():
        raise ConfigValidationError(f"pyproject.toml not found at {pyproject_path}")
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_info = make_wheel_in(pyproject_path, out_dir)
    return Path(str(wheel_info.file))


def resolve_runtime_dependency_closure(
    package_source_dir: Path,
    *,
    target_env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Walk the complete PEP 508 transitive runtime dependency closure and validate pinned installed versions."""
    pyproject_path = package_source_dir / "pyproject.toml"
    raw = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = raw.get("project", {})
    raw_deps = project.get("dependencies", []) if isinstance(project, Mapping) else []
    env: Mapping[str, str] = target_env if target_env is not None else _default_marker_env()

    visited_extras: dict[str, set[str]] = {}
    queue: list[tuple[str, frozenset[str]]] = []

    def _enqueue(req: Requirement, *, active_extras: frozenset[str]) -> None:
        if not _requirement_applies(req, env=env, active_extras=active_extras):
            return
        canon = canonicalize_name(req.name)
        dist = importlib.metadata.distribution(canon)
        installed_ver = Version(dist.version)
        if not req.specifier.contains(installed_ver, prereleases=True):
            raise ConfigValidationError(
                f"installed dependency {canon}=={installed_ver} violates required specifier '{req}'"
            )
        req_extras = frozenset(extra.lower() for extra in req.extras)
        seen = visited_extras.get(canon)
        if seen is None:
            visited_extras[canon] = set(req_extras)
            queue.append((canon, req_extras))
        elif not req_extras.issubset(seen):
            new_extras = req_extras - seen
            seen.update(new_extras)
            queue.append((canon, frozenset(new_extras)))

    for dep in raw_deps:
        try:
            req = Requirement(str(dep).strip())
        except InvalidRequirement as exc:
            raise ConfigValidationError(f"invalid dependency in pyproject.toml: {dep!r}") from exc
        _enqueue(req, active_extras=frozenset())

    while queue:
        current, extras = queue.pop(0)
        dist = importlib.metadata.distribution(current)
        for raw_req in dist.requires or []:
            try:
                child = Requirement(raw_req)
            except InvalidRequirement as exc:
                raise ConfigValidationError(
                    f"invalid Requires-Dist '{raw_req}' in installed distribution '{current}'"
                ) from exc
            _enqueue(child, active_extras=extras)

    return tuple(sorted(visited_extras))


def pack_installed_dependency_wheels(
    out_dir: Path,
    *,
    dist_names: Sequence[str],
) -> tuple[Path, ...]:
    """Repack installed pinned distributions from the active environment into PEP 427 wheels with compatible tags."""
    out_dir.mkdir(parents=True, exist_ok=True)
    supported_tags = list(sys_tags())
    supported_rank = {tag: idx for idx, tag in enumerate(supported_tags)}
    wheels: list[Path] = []
    for dist_name in sorted(set(dist_names)):
        dist = importlib.metadata.distribution(dist_name)
        wheel_text = dist.read_text("WHEEL") or ""
        raw_tags = [line.removeprefix("Tag:").strip() for line in wheel_text.splitlines() if line.startswith("Tag:")]
        best_tag_str = "py3-none-any"
        best_rank = len(supported_rank) + 1
        for raw_tag in raw_tags:
            for parsed_tag in parse_tag(raw_tag):
                rank = supported_rank.get(parsed_tag, len(supported_rank) + 1)
                if rank < best_rank:
                    best_rank = rank
                    best_tag_str = raw_tag
        if best_rank > len(supported_rank) and raw_tags:
            best_tag_str = raw_tags[0]

        norm_name = re.sub(r"[-_.]+", "_", dist.metadata["Name"]).strip("_")
        wheel_filename = f"{norm_name}-{dist.version}-{best_tag_str}.whl"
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
        parsed = _parse_wheel(data, filename=wheel.name)
        req_lines.append(f"{parsed.name}=={parsed.version} --hash=sha256:{parsed.sha256}")
        wheel_payloads.append((f"wheels/{wheel.name}", data))

    output_archive.parent.mkdir(parents=True, exist_ok=True)
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")
    req_bytes = ("\n".join(req_lines) + "\n").encode("utf-8")

    with (
        output_archive.open("wb") as raw_archive,
        gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=raw_archive, mtime=0) as gz_stream,
        tarfile.open(fileobj=gz_stream, mode="w") as tar,
    ):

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
    """Build the primary wheel via Flit and package it with its verified dependency wheelhouse."""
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


def _parse_pinned_requirement_line(line: str) -> tuple[str, Version, tuple[str, ...]]:
    """Parse a strict `<name>==<version> --hash=sha256:<hex>` line from requirements.txt."""
    hashes = tuple(_REQ_HASH_OPTION_RE.findall(line))
    if not hashes:
        raise ConfigValidationError(f"requirements.txt line missing --hash=sha256: {line}")
    req_part = _REQ_HASH_OPTION_RE.sub("", line).strip()
    if "--" in req_part:
        raise ConfigValidationError(f"unsupported pip option in requirements.txt line: {line}")
    try:
        req = Requirement(req_part)
    except InvalidRequirement as exc:
        raise ConfigValidationError(f"invalid requirement in requirements.txt line '{line}': {exc}") from exc
    if req.marker is not None or req.extras:
        raise ConfigValidationError(f"pinned requirements.txt line must not carry markers or extras: {line}")
    specs = list(req.specifier)
    if len(specs) != 1 or specs[0].operator != "==":
        raise ConfigValidationError(f"requirements.txt line must use an exact == version pin: {line}")
    try:
        pinned_version = Version(specs[0].version)
    except InvalidVersion as exc:
        raise ConfigValidationError(f"invalid pinned version in requirements.txt line '{line}': {exc}") from exc
    return canonicalize_name(req.name), pinned_version, hashes


def verify_release_bundle(
    archive_path: Path,
    *,
    expected_sha256: str,
    target_env: Mapping[str, str] | None = None,
    target_tags: frozenset[Tag] | None = None,
) -> ReleaseBundleSummary:
    """Verify SHA-256, archive safety, app-package.json v1, per-line hash-bound pins, tags, and complete PEP 508 closure."""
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

        env: Mapping[str, str] = target_env if target_env is not None else _default_marker_env()
        allowed_tags: frozenset[Tag] = target_tags if target_tags is not None else frozenset(sys_tags())

        wheels_by_hash: dict[str, _ParsedWheel] = {}
        wheels_by_dist: dict[str, list[_ParsedWheel]] = {}
        for name, payload in wheel_members.items():
            parsed = _parse_wheel(payload, filename=name)
            wheels_by_hash[parsed.sha256] = parsed
            wheels_by_dist.setdefault(parsed.canonical_name, []).append(parsed)

        req_lines = [
            line.strip()
            for line in files[req_name].decode("utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if not req_lines:
            raise ConfigValidationError("requirements.txt must not be empty")

        # Bind each requirements.txt line to its exact matching packaged wheel(s) and compatible target tag.
        pinned_wheels: dict[str, _ParsedWheel] = {}
        for line in req_lines:
            req_canon, req_ver, line_hashes = _parse_pinned_requirement_line(line)
            if req_canon in pinned_wheels:
                raise ConfigValidationError(f"duplicate requirement entry for '{req_canon}' in requirements.txt")
            compatible_match: _ParsedWheel | None = None
            for digest in line_hashes:
                wheel = wheels_by_hash.get(digest)
                if wheel is None:
                    raise ConfigValidationError(
                        f"requirements.txt hash {digest} for '{req_canon}=={req_ver}' matches no packaged wheel"
                    )
                if wheel.canonical_name != req_canon or wheel.version != req_ver:
                    raise ConfigValidationError(
                        f"requirements.txt entry '{req_canon}=={req_ver}' hash binds mismatched wheel '{wheel.canonical_name}=={wheel.version}'"
                    )
                if wheel.tags & allowed_tags:
                    compatible_match = wheel
            if compatible_match is None:
                raise ConfigValidationError(
                    f"no packaged wheel for '{req_canon}=={req_ver}' matches target Python/platform tags"
                )
            pinned_wheels[req_canon] = compatible_match

        expected_pkg = canonicalize_name(str(parsed_manifest["package"]))
        expected_version = Version(str(parsed_manifest["version"]))
        primary = pinned_wheels.get(expected_pkg)
        if primary is None:
            raise ConfigValidationError(
                f"release archive requirements.txt does not pin primary distribution '{expected_pkg}=={expected_version}'"
            )
        if primary.version != expected_version:
            raise ConfigValidationError(
                f"primary wheel version '{primary.version}' does not match manifest version '{expected_version}'"
            )
        if entrypoint_script not in primary.console_scripts:
            raise ConfigValidationError(
                f"primary wheel entry_points.txt does not expose declared entrypoint '{entrypoint_script}'"
            )

        # Walk the complete transitive PEP 508 closure from primary, verifying specifiers and extras.
        verified_extras: dict[str, set[str]] = {primary.canonical_name: set()}
        queue: list[tuple[_ParsedWheel, frozenset[str]]] = [(primary, frozenset())]
        while queue:
            current_wheel, active_extras = queue.pop(0)
            for req in current_wheel.requires_dist:
                if not _requirement_applies(req, env=env, active_extras=active_extras):
                    continue
                dep_canon = canonicalize_name(req.name)
                dep_wheel = pinned_wheels.get(dep_canon)
                if dep_wheel is None:
                    raise ConfigValidationError(
                        f"release wheelhouse is incomplete; missing pinned dependency '{req}' required by '{current_wheel.canonical_name}'"
                    )
                if not req.specifier.contains(dep_wheel.version, prereleases=True):
                    raise ConfigValidationError(
                        f"packaged dependency '{dep_canon}=={dep_wheel.version}' violates '{req}' required by '{current_wheel.canonical_name}'"
                    )
                req_extras = frozenset(e.lower() for e in req.extras)
                seen = verified_extras.get(dep_canon)
                if seen is None:
                    verified_extras[dep_canon] = set(req_extras)
                    queue.append((dep_wheel, req_extras))
                elif not req_extras.issubset(seen):
                    new_extras = req_extras - seen
                    seen.update(new_extras)
                    queue.append((dep_wheel, frozenset(new_extras)))

    return ReleaseBundleSummary(
        archive_path=archive_path,
        sha256=actual,
        package=str(parsed_manifest["package"]),
        version=str(parsed_manifest["version"]),
        manifest=parsed_manifest,
    )
