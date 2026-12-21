"""Export node: QGIS's own "Save Vector Layer as…" / "Save Raster Layer as…" dialogs.

The dialog opens on the data that arrives at the node (the last run's result),
filled with the node's current settings where QGIS allows it, and its choices
are stored in the node's Export settings (qgis_nodes/export_settings.py).
Nothing is written here: the file is written on "Run full".
"""

from __future__ import annotations

from typing import Any, Callable

from qgis.core import QgsRasterLayer, QgsVectorLayer
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QCheckBox, QComboBox, QLineEdit, QRadioButton, QTableWidget, QWidget

from ..qgis_nodes import export_settings as es
from .style_editor import source_layer

WIDGET = "export"
_CHECKED = Qt.CheckState.Checked
_UNCHECKED = Qt.CheckState.Unchecked


def _dialog_accepted(result: Any) -> bool:
    return bool(int(getattr(result, "value", result)))


def has_vector_dialog() -> bool:
    """QgsVectorLayerSaveAsDialog is in QGIS's Python API only in newer QGIS 3 versions (not 3.28)."""
    from qgis import gui

    return hasattr(gui, "QgsVectorLayerSaveAsDialog")


def vector_dialog(layer: QgsVectorLayer, parent=None):
    from qgis.gui import QgsVectorLayerSaveAsDialog as Dialog

    option = Dialog.Option
    # Not offered: adding to the map, selected features only, symbology and metadata
    # (the node saves the style of Style / Labels nodes itself).
    options = Dialog.Options(option.DestinationCrs) | option.Fields | option.GeometryType | option.Extent
    return Dialog(layer, options, parent)


def raster_dialog(layer: QgsRasterLayer, parent=None):
    from qgis.gui import QgsRasterLayerSaveAsDialog as Dialog

    dialog = Dialog(layer, layer.dataProvider(), layer.extent(), layer.crs(), layer.crs(), parent)
    # Raw data only: a rendered image would bake the current look into the pixels.
    raw = dialog.findChild(QRadioButton, "mRawModeRadioButton")
    rendered = dialog.findChild(QRadioButton, "mRenderedModeRadioButton")
    if raw is not None and rendered is not None:
        raw.setChecked(True)
        rendered.setEnabled(False)
        rendered.setToolTip("QNodes exports the data itself (raw data).")
    tiles = dialog.findChild(QCheckBox, "mTileModeCheckBox")
    if tiles is not None:
        tiles.setChecked(False)
        tiles.setEnabled(False)
    return dialog


def _crs_selector(dialog):
    """The dialog's CRS widget (PyQt sees it as a plain QWidget, so cast it)."""
    from qgis.gui import QgsProjectionSelectionWidget

    widget = dialog.findChild(QWidget, "mCrsSelector")
    if widget is None or widget.metaObject().className() != "QgsProjectionSelectionWidget":
        return None
    try:
        from qgis.PyQt import sip
    except ImportError:  # pragma: no cover
        import sip
    return sip.cast(widget, QgsProjectionSelectionWidget)


def prefill(dialog, settings: dict[str, Any], path: str) -> None:
    """Best effort: QGIS has no API to fill these dialogs, so set their widgets."""
    from qgis.gui import QgsFileWidget

    formats = dialog.findChild(QComboBox, "mFormatComboBox")
    if formats is not None and settings.get("driver"):
        index = formats.findData(settings["driver"])
        if index >= 0:
            formats.setCurrentIndex(index)
    file_widget = dialog.findChild(QgsFileWidget, "mFilename")
    if file_widget is not None and (path or settings.get("path")):
        file_widget.setFilePath(path or settings["path"])
    selector = _crs_selector(dialog)
    if selector is not None and settings.get("crs"):
        crs = es._crs(settings["crs"])
        if crs.isValid():
            selector.setCrs(crs)
    name = dialog.findChild(QLineEdit, "leLayername")
    if name is not None and settings.get("layer_name"):
        name.setText(settings["layer_name"])
    table = dialog.findChild(QTableWidget, "mAttributeTable")
    if table is not None and settings.get("fields") is not None:
        wanted = list(settings["fields"])
        renamed = dict(zip(wanted, settings.get("export_names") or []))
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None:
                continue
            item.setCheckState(_CHECKED if item.text() in wanted else _UNCHECKED)
            export_name = table.item(row, 1)
            if export_name is not None and item.text() in renamed:
                export_name.setText(renamed[item.text()])


def open_dialog(scene, layer, settings: dict[str, Any], path: str) -> dict[str, Any] | None:
    """Show the right dialog for `layer`; its settings, or None when canceled."""
    parent = scene.dialog_parent()
    if isinstance(layer, QgsRasterLayer):
        dialog, read = raster_dialog(layer, parent), es.from_raster_dialog
    else:
        dialog, read = vector_dialog(layer, parent), es.from_vector_dialog
    try:
        if settings.get("kind") == (es.RASTER if isinstance(layer, QgsRasterLayer) else es.VECTOR):
            prefill(dialog, settings, path)
        else:
            prefill(dialog, {}, path)
        if not _dialog_accepted(dialog.exec()):
            return None
        return read(dialog, layer)
    finally:
        dialog.deleteLater()


def edit(scene, item, show: Callable | None = None) -> bool:
    """Open the export dialog for an Export node. Returns True when its settings changed.
    `show(layer, settings, path)` replaces the dialog in tests."""
    node_type = item.node_type
    sdef = next((s for s in node_type.inputs if s.meta.get("widget") == WIDGET), None) if node_type else None
    if sdef is None:
        return False
    layer = source_layer(scene, item)
    if layer is None:
        links = scene.graph.links_into(item.node.id, "layer")
        if links:  # connected, but that part of the graph has not run yet: preview it first
            scene.request_run_node(links[0].from_node)
            scene.show_message("Reading the data to export (preview run)… click again when it is done.")
        else:
            scene.show_message("Connect a layer to the Export node first.")
        return False
    if not isinstance(layer, (QgsVectorLayer, QgsRasterLayer)):
        scene.show_message(f"Export settings are for vector and raster layers, not {type(layer).__name__}.")
        return False
    if isinstance(layer, QgsVectorLayer) and not has_vector_dialog():
        scene.show_message(
            "Export settings for vector layers need a newer QGIS; use Path and Format instead."
        )
        return False
    if isinstance(layer, QgsRasterLayer) and layer.providerType() != "gdal":
        scene.show_message("This raster cannot be exported with settings; use Path and Format instead.")
        return False
    current = item.node.values.get(sdef.name) or {}
    current = current if isinstance(current, dict) else {}
    path = str(item.node.values.get("path") or "")
    new = (show or (lambda lyr, s, p: open_dialog(scene, lyr, s, p)))(layer, current, path)
    if not new:
        return False
    values: dict[str, Any] = {sdef.name: new}
    if new.get("path"):
        values["path"] = new["path"]  # the Path field shows the file; editing it moves the export
    if new == current and values.get("path", path) == path:
        return False
    scene.set_values(item.node.id, values, "Export settings")
    return True
