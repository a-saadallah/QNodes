"""Export graph as Processing tool: name, library folder, and which values people can set."""

from __future__ import annotations

from qgis.core import QgsProject
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..core.graphtool import Plan, node_label
from .graphbar import plugin_icon

ROLE = Qt.ItemDataRole.UserRole


def _short(value) -> str:
    text = "" if value is None else str(value)
    return text if len(text) <= 40 else text[:39] + "…"


def default_names(graph, p: Plan) -> dict[str, str]:
    """Layer inputs: their label or the project layer's name; results: their label."""
    out = {}
    for nid in p.layers:
        node = graph.nodes[nid]
        layer = QgsProject.instance().mapLayer(str(node.values.get("layer") or ""))
        out[nid] = node.label or (layer.name() if layer is not None else node_label(graph, nid))
    for nid in p.results:
        node = graph.nodes[nid]
        if node.label:
            out[nid] = node.label
        elif len(p.results) == 1:
            out[nid] = "Result"
        else:
            src = graph.incoming(nid)
            out[nid] = node_label(graph, src[0].from_node) if src else node_label(graph, nid)
    return out


class ExportToolDialog(QDialog):
    def __init__(
        self,
        graph,
        p: Plan,
        name: str,
        folders: list[tuple[str, str]],
        saved: dict | None = None,
        parent=None,
    ):
        super().__init__(parent)
        saved = saved or {}
        self.setWindowTitle("Export graph as Processing tool")
        self.setWindowIcon(plugin_icon())
        self.resize(640, 520)
        layout = QVBoxLayout(self)
        intro = QLabel(
            "The graph becomes a tool in <b>Processing Toolbox › QNodes</b>: "
            "its layers are the tool's inputs, what its viewers and exports show are its outputs. "
            "Tick the values people may change. "
            "Your graph stays as it is; export again after a change."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.name_edit = QLineEdit(saved.get("name") or name)
        form.addRow("Tool name", self.name_edit)
        self.folder_combo = QComboBox()
        for label, path in folders:
            self.folder_combo.addItem(label, path)
        i = self.folder_combo.findText(saved.get("library", ""))
        if i >= 0:
            self.folder_combo.setCurrentIndex(i)
        form.addRow("Save in", self.folder_combo)
        layout.addLayout(form)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["", "Current value", "Name in the tool"])
        self.tree.setColumnWidth(0, 250)
        self.tree.setColumnWidth(1, 160)
        self.tree.headerItem().setToolTip(
            2, "Double-click a name to change it (Python uses it as the parameter key)"
        )
        layout.addWidget(self.tree, 1)
        names = {**default_names(graph, p), **(saved.get("names") or {})}
        chosen = {(a, b): c for a, b, c in saved.get("params") or []}
        editable = Qt.ItemFlag.ItemIsEditable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

        def section(title: str) -> QTreeWidgetItem:
            item = QTreeWidgetItem(self.tree, [title])
            font = item.font(0)
            font.setBold(True)
            item.setFont(0, font)
            item.setFirstColumnSpanned(True)
            item.setExpanded(True)
            return item

        self.layer_items: list[QTreeWidgetItem] = []
        top = section("Layers (inputs)" if p.layers else "Layers: none (the tool reads no layer)")
        for nid in p.layers:
            item = QTreeWidgetItem(top, [node_label(graph, nid), "", names[nid]])
            item.setData(0, ROLE, nid)
            item.setFlags(editable)
            self.layer_items.append(item)
        self.result_items: list[QTreeWidgetItem] = []
        top = section("Results (outputs)")
        for nid in p.results:
            item = QTreeWidgetItem(top, [node_label(graph, nid), "", names[nid]])
            item.setData(0, ROLE, nid)
            item.setFlags(editable)
            self.result_items.append(item)
        self.setting_items: list[QTreeWidgetItem] = []
        top = section("Values people may change (tick)")
        by_node: dict[str, QTreeWidgetItem] = {}
        for s in p.settings:
            parent_item = by_node.get(s.node_id)
            if parent_item is None:
                parent_item = by_node[s.node_id] = QTreeWidgetItem(top, [s.node_label])
            key = (s.node_id, s.socket)
            item = QTreeWidgetItem(parent_item, [s.label, _short(s.shown), chosen.get(key, s.label)])
            item.setData(0, ROLE, key)
            item.setFlags(editable | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked if key in chosen else Qt.CheckState.Unchecked)
            parent_item.setExpanded(key in chosen)
            self.setting_items.append(item)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Export")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def check(self, node_id: str, socket: str, name: str = "") -> None:
        """Tick a value (tests, scripts)."""
        for item in self.setting_items:
            if tuple(item.data(0, ROLE)) == (node_id, socket):
                item.setCheckState(0, Qt.CheckState.Checked)
                if name:
                    item.setText(2, name)

    def values(self) -> dict:
        names = {it.data(0, ROLE): it.text(2).strip() for it in self.layer_items + self.result_items}
        params = [
            [*tuple(it.data(0, ROLE)), it.text(2).strip() or it.text(0)]
            for it in self.setting_items
            if it.checkState(0) == Qt.CheckState.Checked
        ]
        return {
            "name": self.name_edit.text().strip(),
            "library": self.folder_combo.currentText(),
            "folder": self.folder_combo.currentData(),
            "names": {k: v for k, v in names.items() if v},
            "params": params,
        }
