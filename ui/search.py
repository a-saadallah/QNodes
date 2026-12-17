"""Add-node search popup (Shift+A / Tab / double-click / link dropped on empty space)."""

from __future__ import annotations

from typing import Callable

from qgis.PyQt.QtCore import QPoint, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QFrame, QLineEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout

from ..core import groups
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
HEADER_ROLE = int(Qt.ItemDataRole.UserRole) + 1  # group headers: their name


def _shown(item) -> bool:
    parent = item.parent()
    while parent is not None:
        if not parent.isExpanded():
            return False
        parent = parent.parent()
    return True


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
        self.resize(460, 440)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Search nodes…  (e.g. buffer, clip, raster calc)")
        self.edit.setClearButtonEnabled(True)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(2)
        self.tree.setRootIsDecorated(False)  # groups draw their own ▸/▾
        self.tree.setIndentation(14)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setColumnWidth(0, 240)
        layout.addWidget(self.edit)
        layout.addWidget(self.tree, 1)

        self.edit.textChanged.connect(self.refresh)
        self.edit.returnPressed.connect(self.accept_current)
        self.tree.itemActivated.connect(lambda *_: self.accept_current())
        self.tree.itemClicked.connect(lambda *_: self.accept_current())
        self.tree.itemExpanded.connect(self._mark)
        self.tree.itemCollapsed.connect(self._mark)
        self.edit.installEventFilter(self)
        self.refresh("")

    def candidates(self) -> list[NodeType]:
        return [t for t in self.registry if t.available and (self.filter_fn is None or self.filter_fn(t))]

    def refresh(self, text: str) -> None:
        words = text.lower().split()
        types = self.candidates()
        self.tree.clear()
        if words:
            scored = [(s, t.label.lower(), t) for t in types if (s := score(t, words)) is not None]
            self._show_results([t for _, _, t in sorted(scored, key=lambda x: (x[0], x[1]))][:MAX_RESULTS])
        else:
            self._show_browser(types)
        first = self._first_node()
        if first is not None:
            self.tree.setCurrentItem(first)

    # ---- tree building ------------------------------------------------------------------

    def _header(self, parent, text: str, count: int, top: bool) -> QTreeWidgetItem:
        item = QTreeWidgetItem([text, str(count)])
        item.setData(0, HEADER_ROLE, text)
        font = item.font(0)
        font.setBold(True)
        item.setFont(0, font)
        item.setForeground(0, QColor("#f0f0f0") if top else QColor("#c8c8c8"))
        item.setForeground(1, QColor("#707070"))
        item.setTextAlignment(1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        if parent is None:
            self.tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        return item

    def _node(self, parent, node_type: NodeType, note: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([node_type.label, note])
        item.setData(0, Qt.ItemDataRole.UserRole, node_type.id)
        item.setForeground(1, QColor("#8a8a8a"))
        item.setToolTip(0, node_type.description or node_type.id)
        parent.addChild(item)
        return item

    def _show_browser(self, types: list[NodeType]) -> None:
        """Nothing typed: Favourites, then every group (collapsed) with its sub groups."""
        by_id = {t.id: t for t in types}
        favourites = [by_id[i] for i in FAVOURITES if i in by_id]
        if favourites:
            head = self._header(None, groups.FAVOURITES, len(favourites), True)
            for t in favourites:
                self._node(head, t, groups.group_of(t.category)[0])
            head.setExpanded(True)
        tree: dict[str, dict[str, list[NodeType]]] = {}
        for t in types:
            top, sub = groups.group_of(t.category)
            tree.setdefault(top, {}).setdefault(sub, []).append(t)
        # Few nodes in all (e.g. only those fitting a dragged link): open the groups.
        open_all = len(types) <= 40
        for top in sorted(tree, key=groups.top_rank):
            subs = tree[top]
            head = self._header(None, top, sum(len(v) for v in subs.values()), True)
            flat = len(subs) == 1  # a single sub group: list the nodes directly
            for sub in sorted(subs, key=str.lower):
                parent = head if flat else self._header(head, sub or top, len(subs[sub]), False)
                for t in sorted(subs[sub], key=lambda t: t.label.lower()):
                    self._node(parent, t, groups.provider_of(t.category))
                parent.setExpanded(open_all)
            head.setExpanded(open_all)
        self._mark_all()

    def _show_results(self, results: list[NodeType]) -> None:
        """Search results under their groups, best group first, best match first."""
        heads: dict[str, QTreeWidgetItem] = {}
        for t in results:
            top, sub = groups.group_of(t.category)
            if top not in heads:
                heads[top] = self._header(None, top, 0, True)
            provider = groups.provider_of(t.category)
            self._node(heads[top], t, f"{sub} · {provider}" if sub and provider else sub or provider)
        for head in heads.values():
            head.setText(1, str(head.childCount()))
            head.setExpanded(True)
        self._mark_all()

    def _mark_all(self) -> None:
        for item in self._items():
            if item.data(0, HEADER_ROLE):
                self._mark(item)

    def _mark(self, item: QTreeWidgetItem) -> None:
        """Group headers show an arrow: ▾ open, ▸ closed."""
        name = item.data(0, HEADER_ROLE)
        if name:
            item.setText(0, f"{'▾' if item.isExpanded() else '▸'}  {name}")

    def _items(self):
        stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while stack:
            item = stack.pop(0)
            yield item
            stack[0:0] = [item.child(i) for i in range(item.childCount())]

    def _first_node(self) -> QTreeWidgetItem | None:
        """The first node shown (inside an open group)."""
        for item in self._items():
            if item.data(0, Qt.ItemDataRole.UserRole) and _shown(item):
                return item
        return None

    def accept_current(self) -> None:
        item = self.tree.currentItem()
        if item is None:
            return
        type_id = item.data(0, Qt.ItemDataRole.UserRole)
        if not type_id:  # a group: open or close it
            item.setExpanded(not item.isExpanded())
            return
        self.close()
        self.chosen.emit(type_id)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        from qgis.PyQt.QtCore import QEvent

        if obj is self.edit and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
                self.tree.keyPressEvent(event)
                return True
            if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right) and not self.edit.text():
                self._open_close(event.key() == Qt.Key.Key_Right)  # nothing typed: browse the groups
                return True
            if event.key() == Qt.Key.Key_Escape:
                self.close()
                return True
        return super().eventFilter(obj, event)

    def _open_close(self, open_it: bool) -> None:
        item = self.tree.currentItem()
        if item is None:
            return
        if item.data(0, HEADER_ROLE) and item.isExpanded() != open_it:
            item.setExpanded(open_it)
        elif not open_it and item.parent() is not None:
            self.tree.setCurrentItem(item.parent())  # Left on a node: back to its group
            item.parent().setExpanded(False)
        elif open_it and item.data(0, HEADER_ROLE) and item.childCount():
            self.tree.setCurrentItem(item.child(0))

    def popup(self, screen_pos: QPoint) -> None:
        self.move(screen_pos - QPoint(20, 16))
        self.show()
        self.edit.setFocus()
