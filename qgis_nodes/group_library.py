"""Where the node group library lives: your own folder in the QGIS profile, and an
optional team folder (e.g. on a network drive) set in the QNodes settings."""

from __future__ import annotations

from pathlib import Path

from qgis.core import QgsApplication, QgsSettings

from ..core import grouplib

TEAM_KEY = "qnodes/group_library_team"
MINE, TEAM = "My library", "Team library"


def user_library_dir() -> Path:
    """<QGIS profile>/qnodes/groups"""
    return Path(QgsApplication.qgisSettingsDirPath()) / "qnodes" / "groups"


def team_library_dir() -> str:
    return str(QgsSettings().value(TEAM_KEY, "") or "").strip()


def set_team_library_dir(path: str) -> None:
    path = (path or "").strip()
    if path:
        QgsSettings().setValue(TEAM_KEY, path)
    else:
        QgsSettings().remove(TEAM_KEY)
    configure()


def folders() -> list[tuple[str, str]]:
    out = [(MINE, str(user_library_dir()))]
    if team_library_dir():
        out.append((TEAM, team_library_dir()))
    return out


def configure() -> grouplib.Library:
    """Offer the library folders in every graph (called at start and when settings change)."""
    library = grouplib.Library(folders())
    grouplib.set_library(library)
    return library
