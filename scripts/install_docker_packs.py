"""Build-time only. Install reviewed local packages from a temporary BuildKit mount."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from nexus.pack_cli import PREFIX, packages


def main():
    modules = os.environ.get("NEXUS_TOOL_PACKAGES", "").split(",")
    names = [module.removeprefix(PREFIX) for module in modules]
    if (
        not all(names)
        or len(set(names)) != len(names)
        or set(modules) != set(packages(names))
    ):
        raise SystemExit(
            "Pass unique nexus_tools_* module names or use the core target."
        )
    if bool(shutil.which("bw")) != ("vaultwarden" in names):
        raise SystemExit(
            "Use selected-vault for Vaultwarden, selected for other packs."
        )
    if "vaultwarden" in names:
        with tempfile.TemporaryDirectory() as home:
            subprocess.run(
                ["bw", "--version"],
                env={"PATH": os.environ["PATH"], "HOME": home},
                check=True,
            )
    if any(name.startswith("google_") for name in names):
        modules.append(PREFIX + "google_common")
    roots = [Path("/packs") / module for module in modules]
    if any(
        path.is_symlink() or not (path / "pyproject.toml").is_file() for path in roots
    ):
        raise SystemExit("Missing local tool pack.")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-c",
            "/requirements-runtime.txt",
            *roots,
        ],
        check=True,
    )
    subprocess.run([sys.executable, "-m", "pip", "check"], check=True)
    subprocess.run([sys.executable, "-m", "nexus.selftest"], check=True)


if __name__ == "__main__":
    main()
