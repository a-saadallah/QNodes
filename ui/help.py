"""Opens the QNodes help in the system browser, in the language of QGIS when
a translation exists (help/index.<lang>.html), otherwise in English."""

from __future__ import annotations

import os

from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtGui import QDesktopServices

HELP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "help")
HELP_FILE = os.path.join(HELP_DIR, "index.html")


def qgis_language() -> str:
    """Two-letter language of the QGIS interface, e.g. "de" (empty if unknown)."""
    try:
        from qgis.core import QgsApplication

        return (QgsApplication.locale() or "")[:2].lower()
    except Exception:  # outside QGIS
        return ""


def help_file(language: str | None = None) -> str:
    lang = qgis_language() if language is None else language[:2].lower()
    if lang and lang != "en":
        translated = os.path.join(HELP_DIR, f"index.{lang}.html")
        if os.path.exists(translated):
            return translated
    return HELP_FILE


def help_url(section: str = "", language: str | None = None) -> QUrl:
    url = QUrl.fromLocalFile(help_file(language))
    if section:
        url.setFragment(section)
    return url


def open_help(section: str = "") -> bool:
    """`section`: an anchor in the help, e.g. "sockets" or "status"."""
    path = help_file()
    if not os.path.exists(path):
        return False
    return QDesktopServices.openUrl(help_url(section))
