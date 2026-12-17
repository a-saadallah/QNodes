"""Add-node search popup (Shift+A / Tab / double-click / link dropped on empty space)."""

from __future__ import annotations

from typing import Callable

from qgis.PyQt.QtCore import QPoint, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QFrame, QLineEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout

from ..core.registry import NodeRegistry, NodeType

# Shown before anything is typed: the nodes people reach for first.
FAVOURITES = [
    "qnodes.vector_input",
    "qnodes.raster_input",
    "qnodes.pointcloud_input",
    "qnodes.viewer",
    "qnodes.export",
    "native:buffer",
    "native:clip",
    "native:intersection",
    "native:dissolve",
    "native:reprojectlayer",
    "native:fieldcalculator",
    "native:extractbyexpression",
    "native:joinattributesbylocation",
    "native:centroids",
    "gdal:cliprasterbymasklayer",
    "native:rastercalc",
    "qnodes.math",
    "qnodes.number",
    "qnodes.style_categorized",
    "qnodes.labels_simple",
]
MAX_RESULTS = 150

STYLE = """
QFrame#qnodesSearch { background: #262626; border: 1px solid #111; border-radius: 6px; }
QLineEdit { background: #1b1b1b; color: #eee; border: 1px solid #3d3d3d; border-radius: 4px;
            padding: 4px 6px; selection-background-color: #4772b3; }
QLineEdit:focus { border-color: #4772b3; }
QTreeWidget { background: transparent; color: #ddd; border: none; outline: none; }
QTreeWidget::item { padding: 3px 2px; }
QTreeWidget::item:selected { background: #4772b3; color: white; border-radius: 3px; }
"""


def score(node_type: NodeType, words: list[str]) -> int | None:
    """Lower is better; None = no match. Every word must appear somewhere."""
    label = node_type.label.lower()
    hay = f"{label} {node_type.category.lower()} {node_type.id.lower()} {node_type.description.lower()}"
    if not all(w in hay for w in words):
        return None
    first = words[0]
    if label.startswith(first):
        return 0
    if any(part.startswith(first) for part in label.split()):
        return 1
    if first in label:
        return 2
    return 3


class NodeSearch(QFrame):
    chosen = pyqtSignal(str)

    def __init__(
        self, registry: NodeRegistry, filter_fn: Callable[[NodeType], bool] | None = None, parent=None
    ):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("qnodesSearch")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setStyleSheet(STYLE)
        self.registry = registry
        self.filter_fn = filter_fn
        self.resize(420, 380)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Search nodes…  (e.g. buffer, clip, raster calc)")
        self.edit.setClearButtonEnabled(True)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(2)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setColumnWidth(0, 210)
        layout.addWidget(self.edit)
        layout.addWidget(self.tree, 1)

        self.edit.textChanged.connect(self.refresh)
        self.edit.returnPressed.connect(self.accept_current)
        self.tree.itemActivated.connect(lambda *_: self.accept_current())
        self.tree.itemClicked.connect(lambda *_: self.accept_current())
        self.edit.installEventFilter(self)
        self.refresh("")

    def candidates(self) -> list[NodeType]:
        return [t for t in self.registry if t.available and (self.filter_fn is None or self.filter_fn(t))]

    def refresh(self, text: str) -> None:
        words = text.lower().split()
        types = self.candidates()
        if not words:
            by_id = {t.id: t for t in types}
            results = [by_id[i] for i in FAVOURITES if i in by_id]
            if self.filter_fn is not None or len(results) < 5:
                results += sorted((t for t in types if t.id not in FAVOURITES), key=lambda t: t.label.lower())
        else:
            scored = [(s, t.label.lower(), t) for t in types if (s := score(t, words)) is not None]
            results = [t for _, _, t in sorted(scored, key=lambda x: (x[0], x[1]))]
        self.tree.clear()
        dim = QColor("#8a8a8a")
        for t in results[:MAX_RESULTS]:
            category = t.category.removeprefix("Processing / ")
            item = QTreeWidgetItem([t.label, category])
            item.setData(0, Qt.ItemDataRole.UserRole, t.id)
            item.setForeground(1, dim)
            item.setToolTip(0, t.description or t.id)
            self.tree.addTopLevelItem(item)
        if self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def accept_current(self) -> None:
        item = self.tree.currentItem()
        if item is not None:
            type_id = item.data(0, Qt.ItemDataRole.UserRole)
            self.close()
            self.chosen.emit(type_id)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        from qgis.PyQt.QtCore import QEvent

        if obj is self.edit and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
                self.tree.keyPressEvent(event)
                return True
            if event.key() == Qt.Key.Key_Escape:
                self.close()
                return True
        return super().eventFilter(obj, event)

    def popup(self, screen_pos: QPoint) -> None:
        self.move(screen_pos - QPoint(20, 16))
        self.show()
        self.edit.setFocus()
