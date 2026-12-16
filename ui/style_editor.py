"""Edit a Style or Labels node in QGIS's own layer properties dialog.

The dialog works on a temporary copy of the data that arrives at the node (the
Viewer's preview layer when there is one, so classifying uses real values),
never on a project layer. When the dialog closes, the changed part of the style
is stored in the node; Apply followed by Cancel keeps the applied changes, as
in QGIS.
"""

from __future__ import annotations

from typing import Callable

from qgis.core import QgsMapLayer, QgsRasterLayer, QgsVectorLayer

from ..qgis_nodes import styling
from ..qgis_nodes.style_nodes import stored_xml

PAGES = {"style": "mOptsPage_Style", "labels": "mOptsPage_Labels"}


def source_layer(scene, item) -> QgsMapLayer | None:
    lookup = getattr(scene, "preview_layer", None)
    layer = lookup(item.node.id) if lookup is not None else None
    if layer is None:
        upstream = scene.upstream_layers(item.node.id, "layer")
        layer = upstream[0] if upstream else None
    return layer


def show_properties(scene, layer: QgsMapLayer, page: str) -> None:
    """QGIS's layer properties dialog, opened on `page`; returns when it is closed."""
    iface = scene.iface()
    parent = scene.dialog_parent()
    gui = __import__("qgis.gui", fromlist=["QgsMapCanvas"])
    canvas = iface.mapCanvas() if iface is not None else gui.QgsMapCanvas()
    vector_dialog = getattr(gui, "QgsVectorLayerProperties", None)  # in qgis.gui since 3.32
    raster_dialog = getattr(gui, "QgsRasterLayerProperties", None)
    dialog = None
    if isinstance(layer, QgsVectorLayer) and vector_dialog is not None:
        bar = iface.messageBar() if iface is not None else gui.QgsMessageBar()
        dialog = vector_dialog(canvas, bar, layer, parent)
    elif isinstance(layer, QgsRasterLayer) and raster_dialog is not None:
        dialog = raster_dialog(layer, canvas, parent)
    if dialog is not None:
        dialog.setCurrentPage(page)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
    elif iface is not None:
        iface.showLayerProperties(layer, page)  # older QGIS, other layer types: modal as well
    else:
        raise RuntimeError("the layer properties dialog needs QGIS")


def edit(scene, item, kind: str, show: Callable | None = None) -> bool:
    """Open the editor for a Style ("style") or Labels ("labels") node.
    Returns True when the node's style changed. `show(layer, page)` replaces the
    dialog in tests."""
    node_type = item.node_type
    sdef = next((s for s in node_type.inputs if s.meta.get("widget") == kind), None) if node_type else None
    if sdef is None:
        return False
    base = source_layer(scene, item)
    if base is None:
        links = scene.graph.links_into(item.node.id, "layer")
        if links:  # connected, but that part of the graph has not run yet: preview it first
            scene.request_run_node(links[0].from_node)
            scene.show_message("Reading the data to style (preview run)… click again when it is done.")
        else:
            scene.show_message("Connect a layer to the Style / Labels node first.")
        return False
    stored = stored_xml(item.node.values.get(sdef.name))
    if kind == "labels":
        categories = styling.LABELING
    else:
        categories = styling.SYMBOLOGY | (styling.LABELING if styling.labels_enabled(stored) else 0)
    layer = styling.styled_copy(base)
    layer.setName(f"{item.node.label or node_type.label}: {base.name()}")
    if stored:
        styling.apply_style(layer, stored, categories)
    before = {c: styling.style_xml(layer, c) for c in (styling.SYMBOLOGY, styling.LABELING)}

    (show or (lambda lyr, page: show_properties(scene, lyr, page)))(layer, PAGES[kind])

    after = {c: styling.style_xml(layer, c) for c in before}
    if kind == "style" and after[styling.LABELING] != before[styling.LABELING]:
        categories |= styling.LABELING  # labels edited in the style dialog belong to this node too
    changed = [c for c in before if c & categories and after[c] != before[c]]
    if not changed:
        return False
    value = {"qml": styling.style_xml(layer, categories), "summary": styling.summary(layer, categories)}
    scene.set_value(item.node.id, sdef.name, value)
    return True
