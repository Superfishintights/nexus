"""Check that a local scratch file cannot silently enter a core distribution."""

import importlib.util
from pathlib import Path
import shutil
import subprocess

import pytest


def collect(root):
    source = Path(__file__).resolve().parents[1] / "scripts/build_nexus_bundle.py"
    spec = importlib.util.spec_from_file_location("bundle_builder", source)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    return {f["path"] for f in builder.collect_files(root)}


def test_only_tracked_files_in_git_checkout(tmp_path):
    if not shutil.which("git"):
        pytest.skip("Git is needed for the checkout case")
    core = tmp_path / "nexus"
    core.mkdir()
    (core / "module.py").write_text("value = 42\n")
    (core / "scratch.py").write_text("synthetic = True\n")
    (core / "operator.toml").write_text("private = true\n")
    (core / "link.py").symlink_to("operator.toml")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "add", "nexus/module.py", "nexus/link.py"], cwd=tmp_path, check=True
    )
    assert collect(tmp_path) == {"nexus/module.py"}


def test_archive_build_only_traverses_regular_core_files(tmp_path):
    core = tmp_path / "nexus"
    core.mkdir()
    (core / "pyproject.toml").write_text("")
    (core / "README.md").write_text("Example")
    (core / ".venv").mkdir()
    (core / ".venv" / "local.py").touch()
    (tmp_path / "other.py").touch()
    (core / "link.py").symlink_to(tmp_path / "other.py")
    assert collect(tmp_path) == {"nexus/pyproject.toml", "nexus/README.md"}
