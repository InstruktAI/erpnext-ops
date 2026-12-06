"""Install a local Frappe app directory into a bench via `bench get-app --skip-assets`.

Used by `image/Containerfile` to register in-repo Frappe apps through bench's public CLI
without embedding multi-line shell logic in the Containerfile.
"""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


def _run(command: tuple[str, ...], *, cwd: Path) -> None:
    # git and bench are external CLIs with no in-process Python API available in the build image.
    subprocess.run(command, cwd=cwd, check=True)


def _apply_group_eq_user(path: Path) -> None:
    entry_stat = os.lstat(path)
    if stat.S_ISLNK(entry_stat.st_mode):
        return
    mode = stat.S_IMODE(entry_stat.st_mode)
    target_mode = (mode & ~stat.S_IRWXG) | ((mode & stat.S_IRWXU) >> 3)
    if target_mode != mode:
        os.chmod(path, target_mode)


def mirror_user_bits_to_group(root: Path) -> None:
    """Mirror owner rwx bits onto group bits across `root`, skipping symlinks."""
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        _apply_group_eq_user(current)
        for name in filenames:
            _apply_group_eq_user(current / name)
        for name in dirnames:
            _apply_group_eq_user(current / name)


def install_local_app(bench_dir: Path, source_dir: Path) -> None:
    """Install a local Frappe app from `source_dir` into `bench_dir`."""
    if not bench_dir.is_dir():
        raise FileNotFoundError(f"bench directory does not exist: {bench_dir}")
    if not source_dir.is_dir():
        raise FileNotFoundError(f"app source directory does not exist: {source_dir}")

    apps_dir = bench_dir / "apps"
    before_apps = {entry.name for entry in apps_dir.iterdir()} if apps_dir.is_dir() else set()

    with tempfile.TemporaryDirectory() as tmp_root:
        repo_dir = Path(tmp_root) / "app"
        shutil.copytree(source_dir, repo_dir, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
        _run(("git", "init", "-b", "main"), cwd=repo_dir)
        _run(("git", "add", "."), cwd=repo_dir)
        _run(
            (
                "git",
                "-c",
                "user.name=InstruktAI",
                "-c",
                "user.email=ops@instrukt.ai",
                "commit",
                "-m",
                "Local app snapshot for bench get-app",
            ),
            cwd=repo_dir,
        )
        _run(("bench", "get-app", "--skip-assets", str(repo_dir)), cwd=bench_dir)

    after_apps = {entry.name for entry in apps_dir.iterdir()} if apps_dir.is_dir() else set()
    for installed_name in sorted(after_apps - before_apps):
        git_dir = apps_dir / installed_name / ".git"
        if git_dir.is_dir():
            shutil.rmtree(git_dir)

    mirror_user_bits_to_group(bench_dir)


def main(arguments: list[str]) -> int:
    if len(arguments) != 2:
        print("Usage: python3 install_local_app.py <bench-dir> <app-source-dir>", file=sys.stderr)
        return 2
    install_local_app(Path(arguments[0]), Path(arguments[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
