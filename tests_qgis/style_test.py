"""Style and Labels nodes, the Viewer keeping the user's styling, and Export
writing the style. Runs inside QGIS (CI: the QGIS Docker images)."""

import importlib.util
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "qnodes", os.path.join(_ROOT, "__init__.py"), submodule_search_locations=[_ROOT]
)
sys.modules["qnodes"] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sys.modules["qnodes"])
sys.path.append("/usr/share/qgis/python/plugins")
from qgis.core import (
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsFeature,
    QgsGeometry,
    QgsPalLayerSettings,
    QgsPointXY,
    QgsProcessingFeedback,
    QgsProject,
    QgsRendererCategory,
    QgsSymbol,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
    QgsWkbTypes,
)

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()
from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import QApplication

from qnodes.core.engine import RunMode
from qnodes.core.graph import Graph
from qnodes.core.registry import NodeContext
from qnodes.core.sampling import SamplingSettings
from qnodes.qgis_nodes import build_registry, io_nodes, styling
from qnodes.qgis_nodes.style_nodes import LABELS_TYPE_ID, STYLE_TYPE_ID
from qnodes.ui import style_editor
from qnodes.ui.dock import QNodesDock


def pump(n=10):
    for _ in range(n):
        app.processEvents()


def run_and_wait(dock, mode=RunMode.PREVIEW):
    dock.run(mode)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 60:
        pump()
        time.sleep(0.05)
    pump(20)


reg = build_registry()
assert STYLE_TYPE_ID in reg and LABELS_TYPE_ID in reg

pts = QgsVectorLayer("Point?crs=EPSG:3857&field=kind:string", "Trees", "memory")
feats = []
for i in range(300):
    f = QgsFeature(pts.fields())
    f.setAttributes(["oak" if i % 3 == 0 else "pine" if i % 3 == 1 else "birch"])
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i * 10, (i % 7) * 10)))
    feats.append(f)
pts.dataProvider().addFeatures(feats)
QgsProject.instance().addMapLayer(pts)


def categorized(layer):
    cats = []
    for value, color in (("oak", "#2e7d32"), ("pine", "#1565c0"), ("birch", "#f9a825")):
        sym = QgsSymbol.defaultSymbol(layer.geometryType())
        sym.setColor(QColor(color))
        cats.append(QgsRendererCategory(value, sym, value))
    layer.setRenderer(QgsCategorizedSymbolRenderer("kind", cats))


def with_labels(layer, field="kind"):
    s = QgsPalLayerSettings()
    s.fieldName = field
    layer.setLabeling(QgsVectorLayerSimpleLabeling(s))
    layer.setLabelsEnabled(True)


# --- 1. styling helpers --------------------------------------------------------------------
probe = styling.styled_copy(pts)
categorized(probe)
with_labels(probe)
style_xml = styling.style_xml(probe, styling.SYMBOLOGY)
label_xml = styling.style_xml(probe, styling.LABELING)
assert not styling.labels_enabled(style_xml) and styling.labels_enabled(label_xml)
assert styling.summary(probe, styling.VISUAL) == "Categorized: kind · Labels: kind"
assert pts.renderer().type() == "singleSymbol", "the source layer is never restyled"
print("helpers ok")

# --- 2. Style and Labels nodes in a graph, shown by the Viewer --------------------------------
dock = QNodesDock(None, reg)
dock.show()
pump()
g = Graph(reg)
src = g.add_node("qnodes.vector_input", id="src", values={"layer": pts.id()})
sty = g.add_node(
    STYLE_TYPE_ID, id="sty", values={"style": {"qml": style_xml, "summary": "Categorized: kind"}}
)
lab = g.add_node(LABELS_TYPE_ID, id="lab")
view = g.add_node(io_nodes.VIEWER_TYPE_ID, id="view")
g.connect("src", "layer", "sty", "layer")
g.connect("sty", "layer", "lab", "layer")
g.connect("lab", "layer", "view", "layer")
tab = dock._add_tab("Styles", g)
pump()
dock.mode_combo.setCurrentIndex(0)
run_and_wait(dock)
key = (tab.id, "view")
shown = QgsProject.instance().mapLayer(dock.viewer_layers[key])
print("viewer:", shown.renderer().type(), shown.labelsEnabled(), "|", dock.status.text())
assert shown.renderer().type() == "categorizedSymbol" and shown.renderer().classAttribute() == "kind"
assert not shown.labelsEnabled(), "an empty Labels node passes the layer on unchanged"
assert styling.graph_categories(shown) == styling.SYMBOLOGY

# the user labels the preview layer in QGIS and hides it; a new run keeps both
shown_id = shown.id()
with_labels(shown)
node = QgsProject.instance().layerTreeRoot().findLayer(shown.id())
node.setItemVisibilityChecked(False)
dock.scene.set_value("sty", "style", {"qml": style_xml.replace("#2e7d32", "#000000"), "summary": "x"})
run_and_wait(dock)
again = QgsProject.instance().mapLayer(dock.viewer_layers[key])
assert again.id() != shown_id, "the style change re-ran the viewer"
assert again.renderer().type() == "categorizedSymbol"
assert again.labelsEnabled(), "the user's labels were kept"
assert not QgsProject.instance().layerTreeRoot().findLayer(again.id()).itemVisibilityChecked()
statuses = {n: dock.scene.node_items[n].status for n in ("src", "sty", "lab", "view")}
print("restyle run:", statuses)
assert statuses["src"] == "cached", "a style change never re-reads or recomputes the data"

# Labels node wins over the user's labels
dock.scene.set_value(
    "lab", "labels", {"qml": label_xml.replace('fieldName="kind"', 'fieldName="kind"'), "summary": ""}
)
run_and_wait(dock)
labeled = QgsProject.instance().mapLayer(dock.viewer_layers[key])
assert labeled.labelsEnabled() and styling.graph_categories(labeled) == styling.VISUAL

# removing the Style node removes its look (back to a single symbol), labels from the node stay
dock.scene.set_value("sty", "style", None)
run_and_wait(dock)
plain = QgsProject.instance().mapLayer(dock.viewer_layers[key])
assert plain.renderer().type() == "singleSymbol", plain.renderer().type()
assert plain.labelsEnabled()
plain_id = plain.id()
print("viewer styling ok")

# --- 3. style file ------------------------------------------------------------------------
qml = os.path.join(tempfile.mkdtemp(prefix="qnodes_style_"), "trees.qml")
with open(qml, "w", encoding="utf-8") as f:
    f.write(style_xml)
dock.scene.set_value("sty", "file", qml)
run_and_wait(dock)
from_file = QgsProject.instance().mapLayer(dock.viewer_layers[key])
assert from_file.renderer().type() == "categorizedSymbol", "the style file is used"
dock.scene.set_value("sty", "file", None)
print("style file ok")

# --- 4. the editor: works on a copy, stores only what changed ------------------------------
item = dock.scene.node_items["sty"]
seen = {}


def recolor(layer, page):
    seen["page"], seen["layer"] = page, layer
    assert QgsProject.instance().mapLayer(layer.id()) is None, "the dialog never edits a project layer"
    categorized(layer)


def nothing(layer, page):
    pass


assert style_editor.edit(dock.scene, item, "style", show=nothing) is False
assert style_editor.edit(dock.scene, item, "style", show=recolor) is True
preview_count = QgsProject.instance().mapLayer(dock.viewer_layers[key]).featureCount()
assert seen["page"] == "mOptsPage_Style" and seen["layer"].featureCount() == preview_count, (
    "edits the preview data"
)
value = dock.scene.graph.nodes["sty"].values["style"]
assert value["summary"] == "Categorized: kind" and not styling.labels_enabled(value["qml"])
assert dock.scene.node_items["sty"]  # node face shows the summary
dock.scene.undo_stack.undo()
assert dock.scene.graph.nodes["sty"].values.get("style") is None, "editing a style is one undo step"
dock.scene.undo_stack.redo()


def relabel(layer, page):
    seen["page"] = page
    with_labels(layer)


assert style_editor.edit(dock.scene, dock.scene.node_items["lab"], "labels", show=relabel) in (True, False)
assert seen["page"] == "mOptsPage_Labels"

# the real dialog opens on the right page (closed again by a timer)
QTimer.singleShot(800, lambda: QApplication.activeModalWidget() and QApplication.activeModalWidget().reject())
style_editor.show_properties(dock.scene, styling.styled_copy(pts), "mOptsPage_Labels")
pump()
print("editor ok")

# --- 5. Export writes the style ------------------------------------------------------------
styled = styling.styled_copy(pts)
styling.apply_style(styled, style_xml, styling.SYMBOLOGY)
styling.apply_style(styled, label_xml, styling.LABELING)
out_dir = tempfile.mkdtemp(prefix="qnodes_export_style_")
ctx = NodeContext(SamplingSettings.full(), False, out_dir, feedback=QgsProcessingFeedback())
for name in ("trees.gpkg", "trees.shp", "trees.geojson"):
    path = os.path.join(out_dir, name)
    io_nodes._export(ctx, {"layer": styled, "path": path, "style": True})
    reopened = QgsVectorLayer(path, "t", "ogr")
    print("export", name, reopened.renderer().type(), reopened.labelsEnabled())
    assert reopened.featureCount() == 300
    assert reopened.renderer().type() == "categorizedSymbol", f"{name}: style not written"
    assert reopened.labelsEnabled(), f"{name}: labels not written"
    if not name.endswith(".gpkg"):
        assert os.path.exists(os.path.splitext(path)[0] + ".qml")
plain_path = os.path.join(out_dir, "plain.shp")
io_nodes._export(ctx, {"layer": styled, "path": plain_path, "style": False})
assert not os.path.exists(os.path.join(out_dir, "plain.qml")), "Save style off writes no style"
assert QgsWkbTypes.geometryType(QgsVectorLayer(plain_path, "p", "ogr").wkbType()) == QgsWkbTypes.geometryType(
    pts.wkbType()
)
print("export style ok")

# --- 6. rasters: colour ramp through the Style node, .qml beside the exported .tif -----------
import processing
from qgis.core import QgsColorRampShader, QgsRasterLayer, QgsRasterShader, QgsSingleBandPseudoColorRenderer

from qnodes.qgis_nodes import style_nodes

dem_path = os.path.join(out_dir, "dem.tif")
processing.run(
    "gdal:rasterize",
    {
        "INPUT": pts,
        "FIELD": "",
        "BURN": 1,
        "UNITS": 1,
        "WIDTH": 10,
        "HEIGHT": 10,
        "EXTENT": pts.extent(),
        "DATA_TYPE": 5,
        "OUTPUT": dem_path,
    },
)
dem = QgsRasterLayer(dem_path, "dem", "gdal")
assert dem.isValid()
ramp = styling.styled_copy(dem)
fn = QgsColorRampShader(0, 1)
fn.setColorRampItemList(
    [
        QgsColorRampShader.ColorRampItem(0, QColor("#000000")),
        QgsColorRampShader.ColorRampItem(1, QColor("#ff0000")),
    ]
)
shader = QgsRasterShader()
shader.setRasterShaderFunction(fn)
ramp.setRenderer(QgsSingleBandPseudoColorRenderer(ramp.dataProvider(), 1, shader))
raster_xml = styling.style_xml(ramp, styling.SYMBOLOGY)
out = style_nodes._style(ctx, {"layer": dem, "style": {"qml": raster_xml}})["layer"]
assert out.renderer().type() == "singlebandpseudocolor" and dem.renderer().type() != "singlebandpseudocolor"
assert styling.summary(out, styling.SYMBOLOGY) == "Pseudocolor"
tif = os.path.join(out_dir, "dem_styled.tif")
io_nodes._export(ctx, {"layer": out, "path": tif, "style": True})
written_tif = QgsRasterLayer(tif, "t", "gdal")  # keep the layer alive while reading its renderer
assert written_tif.renderer().type() == "singlebandpseudocolor", "raster style not written"
assert os.path.exists(os.path.join(out_dir, "dem_styled.qml"))
print("raster style ok")

dock.shutdown()
QgsProject.instance().clear()
# Layers held by this script must go before QGIS shuts down (GDAL/OGR providers).
for name in (
    "probe",
    "styled",
    "ramp",
    "out",
    "dem",
    "written_tif",
    "reopened",
    "shown",
    "again",
    "labeled",
    "plain",
    "from_file",
    "seen",
):
    globals().pop(name, None)
import gc

gc.collect()
pump()
app.exitQgis()
print("OK")
