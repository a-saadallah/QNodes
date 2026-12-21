"""Developer helper.

    python scripts/deploy.py            link this folder into your QGIS profile (edit code, reload plugin)
    python scripts/deploy.py --zip      build dist/qnodes-<version>.zip for "Install from ZIP"

Options: --profile NAME (default: default), --qgis QGIS3|QGIS4 (default: every one found).
On Windows a directory junction is used, so no admin rights are needed.
"""

from __future__ import annotations

import argparse
import configparser
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT  # the repository root is the plugin folder

# Development files that are not part of the installed plugin.
NOT_IN_ZIP = {
    ".git",
    ".github",
    ".vscode",
    ".gitignore",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "dist",
    "docs",
    "scripts",
    "tests",
    "tests_qgis",
    "pyproject.toml",
    "requirements-dev.txt",
    "pb_tool.cfg",
    "pylintrc",
}

NOT_IN_ZIP_FILES = {"nodepacks/whitebox/make_pack.py"}  # developer tool: builds the pack's JSON


def qgis_base() -> Path:
    if sys.platform.startswith("win"):
        return Path(os.environ["APPDATA"]) / "QGIS"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "QGIS"
    return Path.home() / ".local" / "share" / "QGIS"


def link(profile: str, versions: list[str]) -> None:
    done = False
    for v in versions:
        profile_dir = qgis_base() / v / "profiles" / profile
        if not profile_dir.is_dir():
            continue
        plugins = profile_dir / "python" / "plugins"
        plugins.mkdir(parents=True, exist_ok=True)
        target = plugins / "qnodes"
        if target.exists() or target.is_symlink():
            print(f"exists, leaving as is: {target}")
        elif sys.platform.startswith("win"):
            subprocess.check_call(["cmd", "/c", "mklink", "/J", str(target), str(PLUGIN)])
        else:
            target.symlink_to(PLUGIN, target_is_directory=True)
            print(f"linked {target} -> {PLUGIN}")
        done = True
    if not done:
        sys.exit(f"No QGIS profile '{profile}' found under {qgis_base()}. Start QGIS once first.")
    print("Restart QGIS (or use the 'Plugin Reloader' plugin) and enable QNodes in the Plugin Manager.")


def build_zip() -> Path:
    meta = configparser.ConfigParser()
    meta.read(PLUGIN / "metadata.txt")
    version = meta["general"]["version"]
    out = ROOT / "dist" / f"qnodes-{version}.zip"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(PLUGIN.rglob("*")):
            rel = f.relative_to(PLUGIN)
            if rel.parts[0] in NOT_IN_ZIP or "__pycache__" in rel.parts or f.suffix == ".pyc":
                continue
            if rel.as_posix() in NOT_IN_ZIP_FILES:
                continue
            if f.is_file():
                z.write(f, Path("qnodes") / rel)
    print(f"built {out}")
    warn_placeholders()
    return out


def warn_placeholders() -> None:
    """The donation links in core/support.py must be real before a release."""
    text = (PLUGIN / "core" / "support.py").read_text(encoding="utf-8")
    left = re.findall(r'"(https://[^"]*YOUR-[^"]*)"', text)
    if left:
        print("WARNING: placeholder donation links in core/support.py:", *left, sep="\n  ")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", action="store_true")
    ap.add_argument("--profile", default="default")
    ap.add_argument("--qgis", choices=["QGIS3", "QGIS4"])
    args = ap.parse_args()
    if args.zip:
        build_zip()
    else:
        link(args.profile, [args.qgis] if args.qgis else ["QGIS3", "QGIS4"])


if __name__ == "__main__":
    main()
