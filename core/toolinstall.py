"""Download-and-set-up for external tools: the zip a node pack names for this computer is
unpacked into the QGIS profile, and the tool setting points at it.

A pack declares it in a setting's ``install`` entry, one zip per system::

    settings:
      whitebox_tools:
        find: whitebox_tools
        install:
          windows: https://example.org/tool_win.zip
          linux: https://example.org/tool_linux.zip
          macos: https://example.org/tool_mac_intel.zip
          macos-arm64: https://example.org/tool_mac_apple_silicon.zip   # wins on that machine
        install_size: about 25 MB

Only https (and file, for zips on a team share) URLs are accepted. Nothing is downloaded
without the user's yes (the settings dialog asks, naming the URL and the folder).

Pure Python, no QGIS: the download itself is done by the host (QGIS's network access,
with its proxy settings).
"""

from __future__ import annotations

import os
import platform as _platform
import shutil
import stat
import uuid
import zipfile
from pathlib import Path

from .registry import current_platform

ALLOWED_SCHEMES = ("https://", "file://")
INSTALL_KEYS = ("windows", "linux", "macos", "windows-arm64", "linux-arm64", "macos-arm64")


class InstallError(Exception):
    pass


def machine() -> str:
    """'arm64' or 'x86_64'."""
    m = _platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else "x86_64"


def check_install_spec(spec) -> dict[str, str]:
    """The `install` entry of a setting: {system: url}. Raises ValueError when it is wrong."""
    if not isinstance(spec, dict) or not spec:
        raise ValueError("'install' must map systems (windows, linux, macos, macos-arm64, ...) to zip URLs")
    out = {}
    for key, url in spec.items():
        if key not in INSTALL_KEYS:
            raise ValueError(f"'install': unknown system '{key}' (use {', '.join(INSTALL_KEYS)})")
        url = str(url)
        if not url.lower().startswith(ALLOWED_SCHEMES):
            raise ValueError(f"'install' for {key}: only https:// or file:// URLs ({url})")
        out[key] = url
    return out


def install_url(
    spec: dict[str, str] | None, system: str | None = None, arch: str | None = None
) -> str | None:
    """The zip for this computer (None: the pack offers none)."""
    if not spec:
        return None
    system = system or current_platform()
    arch = arch or machine()
    # A build for this processor wins; otherwise the system's (Apple Silicon runs Intel builds).
    return spec.get(f"{system}-{arch}") or spec.get(system)


def _safe_members(archive: zipfile.ZipFile, dest: Path):
    root = dest.resolve()
    for info in archive.infolist():
        target = (dest / info.filename).resolve()
        if target != root and root not in target.parents:
            raise InstallError(f"the zip file has an entry outside its folder: {info.filename}")
        yield info


def unpack(zip_path: str | Path, target: str | Path, find: list[str] | None = None) -> str:
    """Unpack into `target` (replacing what was there) and return the program path (or the
    folder when nothing is to be found). The old copy is only removed once the new one is
    complete, so a failure keeps a working installation."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    work = target.parent / f".{target.name}_{uuid.uuid4().hex[:8]}"
    try:
        try:
            archive = zipfile.ZipFile(zip_path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise InstallError(f"the download is not a zip file ({exc})") from None
        with archive:
            for info in _safe_members(archive, work):
                archive.extract(info, work)
                mode = (info.external_attr >> 16) & 0o777
                if mode and os.name != "nt":
                    os.chmod(work / info.filename, mode)
        program = find_program(work, find or [])
        if find and program is None:
            raise InstallError(f"the download has no {find[0]} program")
        if program is not None and os.name != "nt":
            os.chmod(program, os.stat(program).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        old = None
        if target.exists():
            old = target.parent / f".{target.name}_old_{uuid.uuid4().hex[:8]}"
            target.rename(old)
        work.rename(target)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
    finally:
        if work.exists():
            shutil.rmtree(work, ignore_errors=True)
    found = find_program(target, find or [])
    return str(found) if found else str(target)


def find_program(folder: str | Path, names: list[str], depth: int = 4) -> Path | None:
    """The first file named like one of `names` (or name.exe), up to `depth` folders deep."""
    if not names:
        return None
    wanted = {f for n in names for f in (n, n + ".exe")}
    folder = Path(folder)
    level = [folder]
    for _ in range(depth):
        nxt = []
        for d in level:
            try:
                entries = sorted(d.iterdir())
            except OSError:
                continue
            for e in entries:
                if e.is_file() and e.name in wanted:
                    return e
            nxt += [e for e in entries if e.is_dir()]
        level = nxt
    return None
