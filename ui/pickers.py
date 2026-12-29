"""Inline editors for node fields that need more than typing.

Field and band lists come from the layer connected upstream (see
GraphScene.upstream_layers): pick a field of what actually arrives at the node.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
)

from ..core.sockets import SocketDef
from ..qgis_nodes import qvalues

if TYPE_CHECKING:
    from .items import NodeItem
    from .scene import GraphScene

# Processing field parameter data types -> check on a QgsField.
_METATYPE_IDS = {1: 10, 3: 12, 4: 1}  # string -> QString, binary -> QByteArray, boolean -> Bool


def _field_ok(field, kind: Any) -> bool:
    if kind in (None, -1):
        return True
    if kind == 0:
        return field.isNumeric()
    if kind == 2:
        return field.isDateOrTime()
    t = field.type()
    return (int(t.value) if hasattr(t, "value") else int(t)) == _METATYPE_IDS.get(kind)


class CheckListDialog(QDialog):
    """Pick several items (fields, bands, options)."""

    def __init__(self, title: str, items: list[tuple[str, Any]], selected: list, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.list = QListWidget()
        for label, value in items:
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, value)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if value in selected else Qt.CheckState.Unchecked)
            self.list.addItem(it)
        all_btn, none_btn = QPushButton("Select all"), QPushButton("Clear")
        all_btn.clicked.connect(lambda: self._set_all(True))
        none_btn.clicked.connect(lambda: self._set_all(False))
        row = QHBoxLayout()
        row.addWidget(all_btn)
        row.addWidget(none_btn)
        row.addStretch(1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.list)
        lay.addLayout(row)
        lay.addWidget(buttons)

    def _set_all(self, on: bool) -> None:
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def selected(self) -> list:
        return [
            self.list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.list.count())
            if self.list.item(i).checkState() == Qt.CheckState.Checked
        ]


def _current(item: NodeItem, sdef: SocketDef) -> Any:
    return item.node.values.get(sdef.name, sdef.default)


def _parent_layer(scene: GraphScene, item: NodeItem, sdef: SocketDef):
    if sdef.meta.get("downstream"):  # field nodes: the layer where their expression is used
        layers, _ = scene.downstream_layers(item.node.id)
        return layers[0] if layers else None
    parent = sdef.meta.get("parent")
    if not parent:
        return None
    layers = scene.upstream_layers(item.node.id, parent)
    return layers[0] if layers else None


def _no_layer_message(scene: GraphScene, item: NodeItem, sdef: SocketDef, what: str) -> None:
    if sdef.meta.get("downstream"):
        _, pending = scene.downstream_layers(item.node.id)
        if pending is not None:
            scene.request_run_node(pending)
            scene.show_message(f"Reading the {what} of the layer this is used on (preview run)… click again.")
        else:
            scene.show_message(
                f"Link this node (directly or through other field nodes) into a node with a layer, e.g. "
                f"Extract by expression or Field calculator, to list its {what}. You can also type it."
            )
        return
    parent = sdef.meta.get("parent")
    label = parent
    if parent and item.node_type is not None:
        try:
            label = item.node_type.input(parent).display_name
        except KeyError:
            pass
    links = scene.graph.links_into(item.node.id, parent) if parent else []
    if links:
        # Connected to a computed node that has not run yet (it may not feed an
        # output): preview just that upstream chain, so its fields are known.
        scene.request_run_node(links[0].from_node)  # pickers read the first layer
        scene.show_message(f"Reading the {what} of “{label}” (preview run)… click again when it is done.")
        return
    scene.show_message(f"Connect a layer to “{label}” to list its {what}. You can also type the value.")


def _menu_or_list(
    scene: GraphScene, item: NodeItem, sdef: SocketDef, screen_pos, options: list[tuple[str, Any]], title: str
) -> None:
    current = _current(item, sdef)
    if sdef.meta.get("multiple"):
        selected = current if isinstance(current, list) else ([] if current is None else [current])
        dlg = CheckListDialog(title, options, selected, scene.dialog_parent())
        if dlg.exec():
            scene.set_value(item.node.id, sdef.name, dlg.selected())
        return
    menu = QMenu()
    if sdef.optional:
        none = menu.addAction("(none)")
        none.setData("__none__")
        menu.addSeparator()
    for label, value in options:
        act = menu.addAction(label)
        act.setCheckable(True)
        act.setChecked(value == current)
        act.setData(value)
    menu.addSeparator()
    typed = menu.addAction("Type…")
    chosen = menu.exec(screen_pos)
    if chosen is None:
        return
    if chosen is typed:
        item.open_editor_for(sdef.name)
    elif chosen.data() == "__none__":
        scene.set_value(item.node.id, sdef.name, None)
    else:
        scene.set_value(item.node.id, sdef.name, chosen.data())


def pick_field(scene: GraphScene, item: NodeItem, sdef: SocketDef, screen_pos) -> None:
    layer = _parent_layer(scene, item, sdef)
    if not isinstance(layer, QgsVectorLayer):
        _no_layer_message(scene, item, sdef, "fields")
        item.open_editor_for(sdef.name)
        return
    kind = sdef.meta.get("field_type")
    options = [(f.name(), f.name()) for f in layer.fields() if _field_ok(f, kind)]
    _menu_or_list(scene, item, sdef, screen_pos, options, f"{sdef.display_name} — fields of {layer.name()}")


# Field types (QVariant / QMetaType ids, the same in Qt5 and Qt6) -> words in the
# "Result field type" options of the field calculators.
_TYPE_WORDS = {
    6: ("decimal", "float", "double"),
    2: ("integer",),
    3: ("integer",),
    4: ("integer",),
    5: ("integer",),
    10: ("text", "string"),
    14: ("date",),
    15: ("time",),
    16: ("date & time", "datetime", "date and time"),
    1: ("boolean",),
}


def field_type_choice(choices: list, field) -> int | None:
    """Index of the result-type option that matches an existing field (None: no match)."""
    kind = field.type()
    words = _TYPE_WORDS.get(int(getattr(kind, "value", kind)))
    if not words:
        return None
    for i, text in enumerate(choices):
        t = str(text).lower()
        if "list" in t or not any(t.startswith(w) for w in words):
            continue
        if words == ("date",) and "time" in t or words == ("time",) and "date" in t:
            continue
        if words[0] == "integer" and "64" in t and int(getattr(kind, "value", kind)) in (2, 3):
            continue  # 32-bit fields: prefer the 32-bit option
        return i
    return None


def pick_field_name(scene: GraphScene, item: NodeItem, sdef: SocketDef, screen_pos) -> None:
    """Field to write: an existing field of the input (updates it; its type, length and
    precision are taken over) or a new name typed in."""
    layer = _parent_layer(scene, item, sdef)
    if not isinstance(layer, QgsVectorLayer):
        _no_layer_message(scene, item, sdef, "fields")
        item.open_editor_for(sdef.name)  # a new name can always be typed
        return
    current = item.node.values.get(sdef.name)
    menu = QMenu()
    header = menu.addAction(f"Update a field of {layer.name()}")
    header.setEnabled(False)
    for f in layer.fields():
        act = menu.addAction(f"{f.name()}    ({f.typeName()})")
        act.setCheckable(True)
        act.setChecked(f.name() == current)
        act.setData(f.name())
    menu.addSeparator()
    new = menu.addAction("New field…")
    chosen = menu.exec(screen_pos)
    if chosen is None:
        return
    if chosen is new:
        item.open_editor_for(sdef.name)
        return
    field = layer.fields().field(chosen.data())
    values = {sdef.name: field.name()}
    type_param = sdef.meta.get("type_param")
    type_def = next((s for s in item.node_type.inputs if s.name == type_param), None) if type_param else None
    if type_def is not None and type_def.meta.get("choices"):
        index = field_type_choice(type_def.meta["choices"], field)
        if index is not None:
            values[type_param] = index
            if field.length() > 0:
                values["FIELD_LENGTH"] = field.length()
            values["FIELD_PRECISION"] = max(field.precision(), 0)
    values = {k: v for k, v in values.items() if any(s.name == k for s in item.node_type.inputs)}
    scene.set_values(item.node.id, values, "Choose field")


def pick_band(scene: GraphScene, item: NodeItem, sdef: SocketDef, screen_pos) -> None:
    layer = _parent_layer(scene, item, sdef)
    if not isinstance(layer, QgsRasterLayer):
        _no_layer_message(scene, item, sdef, "bands")
        item.open_editor_for(sdef.name)
        return
    options = []
    for b in range(1, layer.bandCount() + 1):
        name = layer.bandName(b)
        options.append((f"Band {b}" + (f" — {name}" if name and name != f"Band {b}" else ""), b))
    _menu_or_list(scene, item, sdef, screen_pos, options, f"{sdef.display_name} — bands of {layer.name()}")


def pick_choices(scene: GraphScene, item: NodeItem, sdef: SocketDef) -> None:
    """Multiple-choice option (enum that allows several values)."""
    choices = sdef.meta.get("choices", [])
    static = sdef.meta.get("static_strings")
    options = [(str(c), c if static else i) for i, c in enumerate(choices)]
    current = _current(item, sdef)
    selected = current if isinstance(current, list) else ([] if current is None else [current])
    dlg = CheckListDialog(sdef.display_name, options, selected, scene.dialog_parent())
    if dlg.exec():
        scene.set_value(item.node.id, sdef.name, dlg.selected())


def _expression_dialog(scene: GraphScene, layer, text: str, title: str) -> str | None:
    from qgis.gui import QgsExpressionBuilderDialog

    context = QgsExpressionContext()
    if layer is not None:
        context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
    else:
        context.appendScope(QgsExpressionContextUtils.globalScope())
        context.appendScope(QgsExpressionContextUtils.projectScope(QgsProject.instance()))
    dlg = QgsExpressionBuilderDialog(layer, text, scene.dialog_parent(), "generic", context)
    dlg.setWindowTitle(title)
    if dlg.exec():
        return dlg.expressionText()
    return None


def edit_expression(scene: GraphScene, item: NodeItem, sdef: SocketDef) -> None:
    if sdef.meta.get("expression_type", 0) != 0:
        # Raster calculator / point cloud expressions: QGIS's own widget knows the syntax.
        scene.open_parameters(item, focus=sdef.name)
        return
    layer = _parent_layer(scene, item, sdef)
    current = _current(item, sdef)
    text = _expression_dialog(scene, layer, current if isinstance(current, str) else "", sdef.display_name)
    if text is not None:
        scene.set_value(item.node.id, sdef.name, text)


def edit_data_defined(scene: GraphScene, item: NodeItem, sdef: SocketDef) -> None:
    """Alt+click on a data-defined value: compute it per feature from an expression."""
    layer = _parent_layer(scene, item, sdef)
    current = _current(item, sdef)
    start = current.get("expression", "") if qvalues.is_property(current) else ""
    if not start and current is not None and not qvalues.is_property(current):
        start = str(current)
    text = _expression_dialog(scene, layer, start, f"{sdef.display_name} (data-defined)")
    if text is None:
        return
    value = qvalues.expression_property(text) if text.strip() else sdef.default
    scene.set_value(item.node.id, sdef.name, value)


def pick_crs(scene: GraphScene, item: NodeItem, sdef: SocketDef) -> None:
    from qgis.gui import QgsProjectionSelectionDialog

    dlg = QgsProjectionSelectionDialog(scene.dialog_parent())
    current = _current(item, sdef)
    if isinstance(current, str) and current:
        dlg.setCrs(QgsCoordinateReferenceSystem(current))
    if sdef.optional and hasattr(dlg, "setShowNoProjection"):
        dlg.setShowNoProjection(True)
    if dlg.exec():
        crs = dlg.crs()
        scene.set_value(item.node.id, sdef.name, qvalues.encode(crs) if crs.isValid() else None)


def _canvas(scene: GraphScene):
    iface = scene.iface()
    return iface.mapCanvas() if iface is not None else None


def _set_map_tool(scene: GraphScene, tool, canvas) -> None:
    previous = canvas.mapTool()
    scene.keep_map_tool(tool)

    def done() -> None:
        canvas.unsetMapTool(tool)
        if previous is not None and previous is not tool:
            canvas.setMapTool(previous)
        scene.keep_map_tool(None)

    tool.qnodes_done = done
    canvas.setMapTool(tool)
    canvas.window().raise_()
    canvas.setFocus()


def pick_extent(scene: GraphScene, item: NodeItem, sdef: SocketDef, screen_pos) -> None:
    canvas = _canvas(scene)
    menu = QMenu()
    use_canvas = draw = None
    if canvas is not None:
        use_canvas = menu.addAction("Use map canvas extent")
        draw = menu.addAction("Draw on map canvas…")
    layers_menu = menu.addMenu("Use layer extent")
    for layer in sorted(QgsProject.instance().mapLayers().values(), key=lambda lyr: lyr.name().lower()):
        act = layers_menu.addAction(layer.name())
        act.setData(layer.id())
    layers_menu.setEnabled(not layers_menu.isEmpty())
    menu.addSeparator()
    typed = menu.addAction("Type… (xmin,xmax,ymin,ymax [EPSG:…])")
    clear = menu.addAction("Clear") if sdef.optional else None
    hint = menu.addAction("Tip: connect a layer to use its extent")
    hint.setEnabled(False)
    chosen = menu.exec(screen_pos)
    if chosen is None:
        return
    nid, name = item.node.id, sdef.name
    if chosen is use_canvas:
        scene.set_value(nid, name, _extent_text(canvas.extent(), canvas.mapSettings().destinationCrs()))
    elif chosen is draw:
        from qgis.gui import QgsMapToolExtent

        tool = QgsMapToolExtent(canvas)

        def got(rect) -> None:
            if not rect.isEmpty():
                scene.set_value(nid, name, _extent_text(rect, canvas.mapSettings().destinationCrs()))
            tool.qnodes_done()

        tool.extentChanged.connect(got)
        _set_map_tool(scene, tool, canvas)
        scene.show_message("Drag a rectangle on the map canvas.")
    elif chosen is typed:
        item.open_editor_for(name)
    elif chosen is clear:
        scene.set_value(nid, name, None)
    elif chosen.data():
        layer = QgsProject.instance().mapLayer(chosen.data())
        if layer is not None:
            scene.set_value(nid, name, _extent_text(layer.extent(), layer.crs()))


def _extent_text(rect, crs) -> str:
    from qgis.core import QgsReferencedRectangle

    return qvalues.encode(QgsReferencedRectangle(rect, crs))


def pick_point(scene: GraphScene, item: NodeItem, sdef: SocketDef, screen_pos) -> None:
    canvas = _canvas(scene)
    menu = QMenu()
    click = menu.addAction("Pick on map canvas…") if canvas is not None else None
    typed = menu.addAction("Type… (x,y [EPSG:…])")
    clear = menu.addAction("Clear") if sdef.optional else None
    chosen = menu.exec(screen_pos)
    if chosen is None:
        return
    nid, name = item.node.id, sdef.name
    if chosen is click:
        from qgis.core import QgsReferencedPointXY
        from qgis.gui import QgsMapToolEmitPoint

        tool = QgsMapToolEmitPoint(canvas)

        def got(point, _button) -> None:
            crs = canvas.mapSettings().destinationCrs()
            scene.set_value(nid, name, qvalues.encode(QgsReferencedPointXY(point, crs)))
            tool.qnodes_done()

        tool.canvasClicked.connect(got)
        _set_map_tool(scene, tool, canvas)
        scene.show_message("Click a point on the map canvas.")
    elif chosen is typed:
        item.open_editor_for(name)
    elif chosen is clear:
        scene.set_value(nid, name, None)


def pick_color(scene: GraphScene, item: NodeItem, sdef: SocketDef) -> None:
    from qgis.gui import QgsColorDialog

    current = _current(item, sdef)
    start = QColor(current) if isinstance(current, str) and current else QColor("#ffffff")
    color = QgsColorDialog.getColor(start, scene.dialog_parent(), sdef.display_name, True)
    if color.isValid():
        scene.set_value(item.node.id, sdef.name, qvalues.encode(color))
