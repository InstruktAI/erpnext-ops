"""Apply version-bound Frappe source patches during the bench image build.

Used by `image/Containerfile` to verify the installed Frappe release matches the pinned
version and apply `image/frappe-patches/<pinned-version>/*.patch` cleanly via `git apply`.
"""

import ast
import subprocess
import sys
from pathlib import Path


class PatchGuardError(RuntimeError):
    """Raised when the installed Frappe source or patch set fails version or apply checks."""


def _read_installed_version(frappe_init: Path) -> str:
    if not frappe_init.is_file():
        raise PatchGuardError(f"installed Frappe package init not found: {frappe_init}")
    try:
        tree = ast.parse(frappe_init.read_text(encoding="utf-8"), filename=str(frappe_init))
    except (OSError, SyntaxError) as exc:
        raise PatchGuardError(f"failed to parse {frappe_init}: {exc}") from exc

    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "__version__" in targets and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                version = node.value.value.strip()
                if version:
                    return version
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "__version__"
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            version = node.value.value.strip()
            if version:
                return version
    raise PatchGuardError(f"__version__ string literal not found in {frappe_init}")


def _run_git_apply(args: tuple[str, ...], *, cwd: Path) -> None:
    # git apply is an external CLI with no Python stdlib API available in the build image.
    completed = subprocess.run(("git", "apply", *args), cwd=cwd, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise PatchGuardError(f"git apply {' '.join(args)} failed (exit {completed.returncode}): {detail}")


def apply_frappe_patches(bench_dir: Path, patches_root: Path, pinned_version: str) -> None:
    """Verify installed Frappe matches `pinned_version` and apply its patch set cleanly."""
    frappe_dir = bench_dir / "apps" / "frappe"
    if not frappe_dir.is_dir():
        raise PatchGuardError(f"installed Frappe app directory does not exist: {frappe_dir}")

    expected_version = pinned_version.removeprefix("v")
    installed_version = _read_installed_version(frappe_dir / "frappe" / "__init__.py")
    if installed_version != expected_version:
        raise PatchGuardError(
            f"installed Frappe version {installed_version!r} does not match pinned version {pinned_version!r}"
        )

    patch_dir = patches_root / pinned_version
    if not patch_dir.is_dir():
        raise PatchGuardError(f"no reviewed Frappe patch directory for pinned version {pinned_version!r}: {patch_dir}")

    patches = sorted(patch_dir.glob("*.patch"))
    if not patches:
        raise PatchGuardError(f"patch directory contains no *.patch files: {patch_dir}")

    patch_args = tuple(str(patch.resolve()) for patch in patches)
    _run_git_apply(("--check", "--", *patch_args), cwd=frappe_dir)
    _run_git_apply(("--", *patch_args), cwd=frappe_dir)


def main(arguments: list[str]) -> int:
    if len(arguments) != 3:
        print("Usage: python3 apply_frappe_patches.py <bench-dir> <patches-root> <pinned-version>", file=sys.stderr)
        return 2
    try:
        apply_frappe_patches(Path(arguments[0]), Path(arguments[1]), arguments[2])
    except PatchGuardError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
