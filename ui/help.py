"""Opens the QNodes help (help/index.html) in the system browser."""

from __future__ import annotations

import os

from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtGui import QDesktopServices

HELP_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "help", "index.html")


def help_url(section: str = "") -> QUrl:
    url = QUrl.fromLocalFile(HELP_FILE)
    if section:
        url.setFragment(section)
    return url


def open_help(section: str = "") -> bool:
    """`section`: an anchor in the help, e.g. "sockets" or "status"."""
    if not os.path.exists(HELP_FILE):
        return False
    return QDesktopServices.openUrl(help_url(section))
