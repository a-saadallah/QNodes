"""Quick style nodes: Single colour, Categorized, Graduated, Raster colours, Simple labels.
Runs inside QGIS (CI: the QGIS Docker images)."""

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
    QgsFeature,
    QgsGeometry,
    QgsProcessingFeedback,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
)

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()
import processing

from qnodes.core import Engine, Graph, RunMode, SamplingMode, SamplingSettings, Status
from qnodes.core.registry import NodeContext
from qnodes.qgis_nodes import build_registry, io_nodes, quick_styles, styling
from qnodes.qgis_nodes.style_nodes import STYLE_TYPES
from qnodes.ui.dock import QNodesDock

reg = build_registry()
for type_id in quick_styles.QUICK_STYLE_TYPES:
    assert type_id in reg and type_id in STYLE_TYPES, type_id
out_dir = tempfile.mkdtemp(prefix="qnodes_quick_style_")
ctx = NodeContext(SamplingSettings.full(), False, out_dir, feedback=QgsProcessingFeedback())


def pump(n=10):
    for _ in range(n):
        app.processEvents()


def layer_with(geometry: str, n: int = 300) -> QgsVectorLayer:
    layer = QgsVectorLayer(
        f"{geometry}?crs=EPSG:3857&field=kind:string&field=height:double", geometry, "memory"
    )
    feats = []
    for i in range(n):
        f = QgsFeature(layer.fields())
        f.setAttributes([("oak", "pine", "birch", "ash")[i % 4], float(i)])
        x, y = i % 20 * 10.0, i // 20 * 10.0
        wkt = {
            "Point": f"POINT({x} {y})",
            "LineString": f"LINESTRING({x} {y}, {x + 5} {y + 5})",
            "Polygon": f"POLYGON(({x} {y}, {x + 5} {y}, {x + 5} {y + 5}, {x} {y}))",
        }[geometry]
        f.setGeometry(QgsGeometry.fromWkt(wkt))
        feats.append(f)
    layer.dataProvider().addFeatures(feats)
    return layer


def compute(type_id: str, **inputs):
    node_type = reg.get(type_id)
    values = {s.name: s.default for s in node_type.inputs}
    values.update(inputs)
    return node_type.compute(ctx, values)["layer"]


pts, lines, polys = layer_with("Point"), layer_with("LineString"), layer_with("Polygon")

# --- 1. Single colour on every geometry type -----------------------------------------------
for layer in (pts, lines, polys):
    out = compute(
        quick_styles.SINGLE_TYPE_ID,
        layer=layer,
        colour="#ffcc0000",
        outline="#ff00ff00",
        width=0.8,
        opacity=50.0,
    )
    sym = out.renderer().symbol()
    assert out.renderer().type() == "singleSymbol" and out is not layer
    assert sym.color().name() == "#cc0000" and abs(sym.opacity() - 0.5) < 1e-6, layer.name()
    assert styling.graph_categories(out) == styling.SYMBOLOGY
    if layer is lines:
        assert abs(sym.width() - 0.8) < 1e-6
    else:
        assert sym.symbolLayer(0).strokeColor().name() == "#00ff00"
        assert abs(sym.symbolLayer(0).strokeWidth() - 0.8) < 1e-6
    if layer is pts:
        assert abs(sym.size() - 2.0) < 1e-6
assert layer.renderer().type() == "singleSymbol" and layer.renderer().symbol().color().name() != "#cc0000"
print("single colour ok")

# --- 2. Categorized: a class per value, stable random colours or a ramp ------------------------
out = compute(quick_styles.CATEGORIZED_TYPE_ID, layer=polys, field="kind")
cats = {c.value(): c.symbol().color().name() for c in out.renderer().categories()}
assert out.renderer().type() == "categorizedSymbol" and out.renderer().classAttribute() == "kind"
assert sorted(cats) == ["ash", "birch", "oak", "pine"], cats
assert cats["oak"] == quick_styles.hash_colour("oak").name(), "random colours are the same every run"
ramped = compute(quick_styles.CATEGORIZED_TYPE_ID, layer=polys, field="kind", colours="Viridis")
colours = [c.symbol().color().name() for c in ramped.renderer().categories()]
assert colours[0] == "#440154" and colours[-1] == "#fde725", colours
inverted = compute(
    quick_styles.CATEGORIZED_TYPE_ID, layer=polys, field="kind", colours="Viridis", invert=True
)
inverted_cats = inverted.renderer().categories()  # keep the list: symbol() points into it
assert inverted_cats[0].symbol().color().name() == "#fde725"
try:
    compute(quick_styles.CATEGORIZED_TYPE_ID, layer=polys, field="height")  # 300 values: fine
    compute(quick_styles.CATEGORIZED_TYPE_ID, layer=layer_with("Point", 1200), field="height")
    raise AssertionError("1200 categories must be refused")
except ValueError as exc:
    assert "Graduated" in str(exc), exc
print("categorized ok")

# --- 3. Graduated: classes from the data, methods, numbers only -----------------------------
out = compute(quick_styles.GRADUATED_TYPE_ID, layer=pts, field="height", classes=4)
ranges = out.renderer().ranges()
assert out.renderer().type() == "graduatedSymbol" and len(ranges) == 4
assert ranges[0].lowerValue() == 0 and ranges[-1].upperValue() == 299
assert ranges[0].symbol().color().name() == "#440154"
for method in quick_styles.METHODS:
    r = compute(quick_styles.GRADUATED_TYPE_ID, layer=pts, field="height", classes=5, method=method)
    assert len(r.renderer().ranges()) >= 2, method
try:
    compute(quick_styles.GRADUATED_TYPE_ID, layer=pts, field="kind")
    raise AssertionError("a text field must be refused")
except ValueError as exc:
    assert "Categorized" in str(exc)
print("graduated ok")

# --- 4. Simple labels ------------------------------------------------------------------------
out = compute(quick_styles.SIMPLE_LABELS_TYPE_ID, layer=lines, field="kind", size=14.0, colour="#ff123456")
settings = out.labeling().settings()
assert out.labelsEnabled() and settings.fieldName == "kind"
assert settings.format().size() == 14.0 and settings.format().color().name() == "#123456"
text_format = settings.format()  # keep the copy: buffer() points into it
assert text_format.buffer().enabled()
assert styling.graph_categories(out) == styling.LABELING and not lines.labelsEnabled()
print("simple labels ok")

# --- 5. Raster colours ---------------------------------------------------------------------
dem_path = os.path.join(out_dir, "dem.tif")
processing.run(
    "gdal:rasterize",
    {
        "INPUT": pts,
        "FIELD": "height",
        "UNITS": 0,
        "WIDTH": 20,
        "HEIGHT": 15,
        "EXTENT": pts.extent(),
        "DATA_TYPE": 5,
        "OUTPUT": dem_path,
    },
)
dem = QgsRasterLayer(dem_path, "dem", "gdal")
assert dem.isValid()
smooth = compute(quick_styles.RASTER_TYPE_ID, layer=dem)
renderer = smooth.renderer()
assert renderer.type() == "singlebandpseudocolor" and dem.renderer().type() != "singlebandpseudocolor"
lo, hi = quick_styles._band_range(dem, 1)
assert (renderer.classificationMin(), renderer.classificationMax()) == (lo, hi), (lo, hi)
assert 0 <= lo < hi <= 299, (lo, hi)
items = renderer.shader().rasterShaderFunction().colorRampItemList()
assert items[0].color.name() == "#440154" and len(items) > 2
stepped = compute(
    quick_styles.RASTER_TYPE_ID, layer=dem, mode="Classes", classes=4, minimum=0.0, maximum=100.0
)
fn = stepped.renderer().shader().rasterShaderFunction()
assert len(fn.colorRampItemList()) == 4 and stepped.renderer().classificationMax() == 100.0
try:
    compute(quick_styles.RASTER_TYPE_ID, layer=dem, band=3)
    raise AssertionError("a missing band must be refused")
except ValueError:
    pass
tif = os.path.join(out_dir, "dem_styled.tif")
io_nodes._export(ctx, {"layer": smooth, "path": tif, "style": True})
written_tif = QgsRasterLayer(tif, "t", "gdal")
assert written_tif.renderer().type() == "singlebandpseudocolor", "raster colours not exported"
print("raster colours ok")

# --- 6. In a graph: classes follow the data that arrives (preview sample vs full run) -------------
g = Graph(reg)
g.add_node("qnodes.vector_input", id="src", values={"layer": polys})
g.add_node(quick_styles.GRADUATED_TYPE_ID, id="grad", values={"field": "height", "classes": 3})
g.add_node(quick_styles.SIMPLE_LABELS_TYPE_ID, id="lab", values={"field": "kind"})
g.connect("src", "layer", "grad", "layer")
g.connect("grad", "layer", "lab", "layer")
engine = Engine(reg)
first10 = SamplingSettings(mode=SamplingMode.FIRST_N, first_n=10)
preview = engine.evaluate(g, mode=RunMode.PREVIEW, sampling=first10)["lab"]
full = engine.evaluate(g, mode=RunMode.FULL)["lab"]
assert preview.status == Status.OK and full.status == Status.OK, (preview.error, full.error)
p_top = preview.outputs["layer"].renderer().ranges()[-1].upperValue()
f_top = full.outputs["layer"].renderer().ranges()[-1].upperValue()
assert p_top == 9 and f_top == 299, (p_top, f_top)
assert full.outputs["layer"].labelsEnabled() and full.outputs["layer"].renderer().type() == "graduatedSymbol"
# a colour change re-runs only the style node(s) after it, never the data before
g.set_value("grad", "colours", "Reds")
again = engine.evaluate(g, mode=RunMode.FULL)
assert again["src"].status == Status.CACHED and again["grad"].status == Status.OK
print("graph ok")

# --- 7. Viewer shows it; Export writes it --------------------------------------------------------
dock = QNodesDock(None, reg)
dock.show()
pump()
QgsProject.instance().addMapLayer(polys)
gv = Graph(reg)
gv.add_node("qnodes.vector_input", id="src", values={"layer": polys.id()})
gv.add_node(quick_styles.CATEGORIZED_TYPE_ID, id="cat", values={"field": "kind"})
gv.add_node(quick_styles.SIMPLE_LABELS_TYPE_ID, id="lab", values={"field": "kind"})
gv.add_node(io_nodes.VIEWER_TYPE_ID, id="view")
gv.connect("src", "layer", "cat", "layer")
gv.connect("cat", "layer", "lab", "layer")
gv.connect("lab", "layer", "view", "layer")
tab = dock._add_tab("Quick", gv)
pump()
dock.run(RunMode.FULL)
t0 = time.time()
while dock.task is not None and time.time() - t0 < 60:
    pump()
    time.sleep(0.05)
pump(20)
shown = QgsProject.instance().mapLayer(dock.viewer_layers[(tab.id, "view")])
assert shown.renderer().type() == "categorizedSymbol" and shown.labelsEnabled(), dock.status.text()
assert dock.preview_layer_after(tab, "cat") is shown, "the style nodes lead to the viewer's layer"
gpkg = os.path.join(out_dir, "quick.gpkg")
io_nodes._export(ctx, {"layer": shown, "path": gpkg, "style": True})
reopened = QgsVectorLayer(gpkg, "q", "ogr")
assert reopened.renderer().type() == "categorizedSymbol" and reopened.labelsEnabled()
print("viewer and export ok")

dock.shutdown()
QgsProject.instance().clear()
for name in ("dem", "written_tif", "smooth", "stepped", "reopened", "shown", "out", "ramped", "inverted"):
    globals().pop(name, None)
for name in ("preview", "full", "again", "renderer", "fn", "items", "sym", "settings", "r"):
    globals().pop(name, None)
import gc

gc.collect()
pump()
app.exitQgis()
print("OK")
