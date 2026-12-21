"""Help › Support QNodes: donation links, opened in the browser. Nothing is sent."""

from __future__ import annotations

from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from ..core import support

HEART = "♥"


def open_link(url: str) -> bool:
    return QDesktopServices.openUrl(QUrl(url))


class SupportDialog(QDialog):
    def __init__(self, parent=None, opener=open_link) -> None:
        super().__init__(parent)
        self.setObjectName("QNodesSupportDialog")
        self.setWindowTitle(support.TITLE)
        self._opener = opener
        self.buttons: dict[str, QPushButton] = {}

        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        title = QLabel(
            f"<h3 style='margin:0'><span style='color:#e0607e'>{HEART}</span> {support.TITLE}</h3>"
        )
        layout.addWidget(title)
        message = QLabel(support.MESSAGE)
        message.setWordWrap(True)
        layout.addWidget(message)
        layout.addSpacing(6)

        for link in support.LINKS:
            button = QPushButton(link.label)
            button.setObjectName(f"QNodesDonate_{link.id}")
            button.setToolTip(link.url)
            button.clicked.connect(lambda _=False, url=link.url: self._opener(url))
            self.buttons[link.id] = button
            layout.addWidget(button)
            note = QLabel(link.description)
            note.setStyleSheet("color: #888; margin-bottom: 4px;")
            note.setWordWrap(True)
            layout.addWidget(note)

        other = QLabel(support.OTHER_WAYS)
        other.setWordWrap(True)
        layout.addSpacing(4)
        layout.addWidget(other)

        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.setMinimumWidth(380)
