"""Functional tests for the version-bound Frappe patch build guard."""

from pathlib import Path

import pytest
from syrupy.assertion import SnapshotAssertion

from image import apply_frappe_patches


def _make_bench(tmp_path: Path, *, installed_version: str, sample_content: str) -> Path:
    bench_dir = tmp_path / "bench"
    frappe_pkg = bench_dir / "apps" / "frappe" / "frappe"
    frappe_pkg.mkdir(parents=True)
    (frappe_pkg / "__init__.py").write_text(
        f'"""Synthetic Frappe package."""\n\n__version__ = "{installed_version}"\n',
        encoding="utf-8",
    )
    (frappe_pkg / "sample.py").write_text(sample_content, encoding="utf-8")
    return bench_dir


def _write_patch(patches_root: Path, version: str, filename: str, diff_text: str) -> None:
    patch_dir = patches_root / version
    patch_dir.mkdir(parents=True, exist_ok=True)
    (patch_dir / filename).write_text(diff_text, encoding="utf-8")


VALID_SAMPLE_PATCH = """\
diff --git a/frappe/sample.py b/frappe/sample.py
index 1111111..2222222 100644
--- a/frappe/sample.py
+++ b/frappe/sample.py
@@ -1,2 +1,2 @@
 def greeting() -> str:
-    return "stock"
+    return "patched"
"""

CONFLICTING_SAMPLE_PATCH = """\
diff --git a/frappe/sample.py b/frappe/sample.py
index 3333333..4444444 100644
--- a/frappe/sample.py
+++ b/frappe/sample.py
@@ -1,2 +1,2 @@
 def missing_symbol() -> str:
-    return "does-not-exist"
+    return "never-applied"
"""


@pytest.mark.functional
def test_apply_frappe_patches_applies_matching_version_cleanly(
    tmp_path: Path,
    snapshot: SnapshotAssertion,
) -> None:
    original = 'def greeting() -> str:\n    return "stock"\n'
    bench_dir = _make_bench(tmp_path, installed_version="16.56.0", sample_content=original)
    patches_root = tmp_path / "frappe-patches"
    _write_patch(patches_root, "v16.56.0", "0001-update-sample.patch", VALID_SAMPLE_PATCH)

    exit_code = apply_frappe_patches.main([str(bench_dir), str(patches_root), "v16.56.0"])

    assert exit_code == 0
    sample_file = bench_dir / "apps" / "frappe" / "frappe" / "sample.py"
    assert sample_file.read_text(encoding="utf-8") == snapshot


@pytest.mark.functional
def test_apply_frappe_patches_refuses_missing_version_directory(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    original = 'def greeting() -> str:\n    return "stock"\n'
    bench_dir = _make_bench(tmp_path, installed_version="16.57.0", sample_content=original)
    patches_root = tmp_path / "frappe-patches"
    _write_patch(patches_root, "v16.56.0", "0001-update-sample.patch", VALID_SAMPLE_PATCH)

    exit_code = apply_frappe_patches.main([str(bench_dir), str(patches_root), "v16.57.0"])

    assert exit_code != 0
    assert capsys.readouterr().err.strip()
    sample_file = bench_dir / "apps" / "frappe" / "frappe" / "sample.py"
    assert sample_file.read_text(encoding="utf-8") == original


@pytest.mark.functional
def test_apply_frappe_patches_refuses_installed_version_mismatch(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    original = 'def greeting() -> str:\n    return "stock"\n'
    bench_dir = _make_bench(tmp_path, installed_version="16.57.0", sample_content=original)
    patches_root = tmp_path / "frappe-patches"
    _write_patch(patches_root, "v16.56.0", "0001-update-sample.patch", VALID_SAMPLE_PATCH)

    exit_code = apply_frappe_patches.main([str(bench_dir), str(patches_root), "v16.56.0"])

    assert exit_code != 0
    assert capsys.readouterr().err.strip()
    sample_file = bench_dir / "apps" / "frappe" / "frappe" / "sample.py"
    assert sample_file.read_text(encoding="utf-8") == original


@pytest.mark.functional
def test_apply_frappe_patches_refuses_unclean_patch_without_modifying_source(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    original = 'def greeting() -> str:\n    return "stock"\n'
    bench_dir = _make_bench(tmp_path, installed_version="16.56.0", sample_content=original)
    patches_root = tmp_path / "frappe-patches"
    _write_patch(patches_root, "v16.56.0", "0001-update-sample.patch", VALID_SAMPLE_PATCH)
    _write_patch(patches_root, "v16.56.0", "0002-conflict.patch", CONFLICTING_SAMPLE_PATCH)

    exit_code = apply_frappe_patches.main([str(bench_dir), str(patches_root), "v16.56.0"])

    assert exit_code != 0
    assert capsys.readouterr().err.strip()
    sample_file = bench_dir / "apps" / "frappe" / "frappe" / "sample.py"
    assert sample_file.read_text(encoding="utf-8") == original
