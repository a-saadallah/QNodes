"""Screenshots for docs/tutorial/index.html.

Run with QGIS's Python (it opens a real window for a moment):
    python-qgis scripts/tutorial_shots.py [scene ...]
Scenes: start search first values fields grid groups export (default: all).
Uses a throwaway QGIS profile, so your own settings are never read or changed.
"""

import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

os.environ["QT_QPA_PLATFORM"] = "windows"
os.environ["QT_SCALE_FACTOR"] = "1.5"
sys.path.insert(0, str(REPO.parent))

from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsMapRendererCustomPainterJob,
    QgsMapSettings,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)

WORK = tempfile.mkdtemp(prefix="qnodes-shots-")
PROFILE = os.path.join(WORK, "profile")
os.makedirs(PROFILE, exist_ok=True)
app = QgsApplication([], True, PROFILE)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402

Processing.initialize()
from qgis.PyQt.QtCore import QPointF, QSize  # noqa: E402
from qgis.PyQt.QtGui import QColor, QImage, QPainter  # noqa: E402

from qnodes.core.engine import RunMode  # noqa: E402
from qnodes.core.sampling import SamplingMode  # noqa: E402
from qnodes.qgis_nodes import build_registry  # noqa: E402
from qnodes.ui.dock import QNodesDock  # noqa: E402

OUT = str(REPO / "docs" / "tutorial" / "img")
ONLY = set(sys.argv[1:])
os.makedirs(OUT, exist_ok=True)
X0, Y0 = 2600000.0, 1200000.0


def pump(sec=0.3):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


# ---- data ---------------------------------------------------------------------------------
random.seed(4)
trees = QgsVectorLayer("Point?crs=EPSG:2056&field=species:string&field=height:double", "Trees", "memory")
fs = []
for _ in range(1500):
    f = QgsFeature(trees.fields())
    f.setGeometry(
        QgsGeometry.fromPointXY(QgsPointXY(X0 + random.uniform(0, 1000), Y0 + random.uniform(0, 1000)))
    )
    f["species"] = random.choice(["oak", "beech", "lime"])
    f["height"] = round(random.uniform(4, 30), 1)
    fs.append(f)
trees.dataProvider().addFeatures(fs)
trees.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple({"color": "#2e7d32", "size": "1.2"})))
parcels = QgsVectorLayer("Polygon?crs=EPSG:2056&field=parcel:integer", "Parcels", "memory")
fs = []
for i in range(5):
    for j in range(5):
        f = QgsFeature(parcels.fields())
        r = QgsRectangle(X0 + i * 200, Y0 + j * 200, X0 + i * 200 + 200, Y0 + j * 200 + 200)
        f.setGeometry(QgsGeometry.fromRect(r))
        f["parcel"] = i * 5 + j + 1
        fs.append(f)
parcels.dataProvider().addFeatures(fs)
parcels.setRenderer(
    QgsSingleSymbolRenderer(
        QgsFillSymbol.createSimple({"color": "#f4f1ea", "outline_color": "#9e9e9e", "outline_width": "0.3"})
    )
)
QgsProject.instance().addMapLayers([parcels, trees])

dock = QNodesDock(None, build_registry())
dock.resize(1250, 680)
dock.show()
pump(1)
s = dock.scene
g = s.graph


def clear():
    for n in list(g.nodes):
        g.remove_node(n)
    g.frames.clear()
    s._rebuild()
    pump()


def add(t, x, y, **v):
    return s.add_node(t, QPointF(x, y), v or None).node.id


def run(mode=RunMode.PREVIEW, wait=90):
    dock.run(mode)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < wait:
        app.processEvents()
        time.sleep(0.02)
    pump(0.8)
    errors = {i.node.type_id: i.error for i in s.node_items.values() if i.status == "error"}
    print("  status:", dock.status.text(), "errors:", errors or "none")


def sample(mode, pct=None):
    dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(mode.value))
    if pct is not None and hasattr(dock, "fraction_spin"):
        dock.fraction_spin.setValue(pct)
    pump()


def shot(name, frame=True):
    s.clearSelection()
    if frame:
        dock.view.frame()
    pump(0.6)
    dock.grab().save(os.path.join(OUT, name + ".png"))
    print("  saved", name)


def viewer_layer(viewer_id):
    lid = dock.viewer_layers.get((dock.active.id, viewer_id))
    return QgsProject.instance().mapLayer(lid) if lid else None


def map_shot(name, layers, extent=None, size=(900, 600)):
    layers = [lyr for lyr in layers if lyr is not None]
    ms = QgsMapSettings()
    ms.setLayers(layers)  # first is drawn on top
    ms.setDestinationCrs(trees.crs())
    ms.setOutputSize(QSize(*size))
    ms.setOutputDpi(144)
    ms.setBackgroundColor(QColor("white"))
    if extent is None:
        extent = QgsRectangle()
        for lyr in layers:
            extent.combineExtentWith(lyr.extent())
        extent = extent.buffered(max(extent.width(), extent.height()) * 0.04)
    ms.setExtent(extent)
    img = QImage(QSize(*size), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor("white"))
    p = QPainter(img)
    job = QgsMapRendererCustomPainterJob(ms, p)
    job.start()
    job.waitForFinished()
    p.end()
    img.save(os.path.join(OUT, name + ".png"))
    print("  saved", name)


def scene(name):
    return not ONLY or name in ONLY


# ---- 1: a new graph ----------------------------------------------------------------------
if scene("start"):
    print("start")
    dock.graph_bar.set_tab_name(0, "Graph 1")
    shot("01-new-graph")

# ---- 1b: the node search -------------------------------------------------------------------
if scene("search"):
    print("search")
    clear()
    tr = add("qnodes.vector_input", 0, 0, layer=trees.id())
    s._rebuild()
    dock.view.frame()
    dock.view.scale(0.6, 0.6)
    dock.view.centerOn(s.node_items[tr].sceneBoundingRect().center() + QPointF(380, 0))
    pump(0.5)
    from qnodes.ui.search import NodeSearch

    pop = NodeSearch(dock.registry if hasattr(dock, "registry") else s.registry, parent=dock.view)
    vp = dock.view.viewport()
    r = vp.rect()
    from qgis.PyQt.QtCore import QPoint

    at = vp.mapToGlobal(QPoint(int(r.width() * 0.5), int(r.height() * 0.22)))
    pop.popup(at)
    pop.edit.setText("translate")
    pump(0.8)
    base = dock.grab().toImage()
    top = pop.grab().toImage()
    rel = dock.mapFromGlobal(pop.mapToGlobal(pop.rect().topLeft()))
    dpr = base.devicePixelRatio()
    p = QPainter(base)
    p.drawImage(rel, top)
    p.end()
    base.save(os.path.join(OUT, "01b-search.png"))
    pop.close()
    print("  saved 01b-search")

# ---- 2: first graph: trees -> buffer -> viewer ---------------------------------------------
if scene("first"):
    print("first")
    clear()
    dock.graph_bar.set_tab_name(0, "Tree buffers")
    tr = add("qnodes.vector_input", 0, 0, layer=trees.id())
    buf = add("native:buffer", 320, -20, DISTANCE=8.0)
    v = add("qnodes.viewer", 680, 0)
    g.connect(tr, "layer", buf, "INPUT")
    g.connect(buf, "OUTPUT", v, "layer")
    s._rebuild()
    sample(SamplingMode.REGION)
    run()
    shot("02-first-graph")
    zoom = QgsRectangle(X0 + 300, Y0 + 300, X0 + 700, Y0 + 566)
    map_shot("02-first-map", [trees, viewer_layer(v), parcels], zoom)

# ---- 3: values drive tools: number -> math -> buffer; dissolve; intersection ----------------
if scene("values"):
    print("values")
    clear()
    dock.graph_bar.set_tab_name(0, "Tree cover")
    tr = add("qnodes.vector_input", 0, 0, layer=trees.id())
    num = add("qnodes.number", 0, 170, value=4.0)
    m = add("qnodes.math", 250, 150, operation="multiply", b=1.5)
    buf = add("native:buffer", 520, -20, DISSOLVE=False)
    dis = add("native:dissolve", 880, -20)
    pa = add("qnodes.vector_input", 520, 360, layer=parcels.id())
    inter = add("native:intersection", 1200, 120)
    sty = add("qnodes.style_single", 1560, 120, colour="#ff4caf50", outline="#ff1b5e20")
    v = add("qnodes.viewer", 1880, 140)
    c = g.connect
    c(sty, "layer", v, "layer")
    c(num, "value", m, "a")
    c(m, "value", buf, "DISTANCE")
    c(tr, "layer", buf, "INPUT")
    c(buf, "OUTPUT", dis, "INPUT")
    c(dis, "OUTPUT", inter, "INPUT")
    c(pa, "layer", inter, "OVERLAY")
    c(inter, "OUTPUT", sty, "layer")
    s._rebuild()
    sample(SamplingMode.NONE)
    run()
    shot("03-values-graph")
    map_shot("03-values-map", [viewer_layer(v), parcels])

# ---- 4: field nodes: per-tree buffer distance --------------------------------------------
if scene("fields"):
    print("fields")
    clear()
    dock.graph_bar.set_tab_name(0, "Crowns by species")
    tr = add("qnodes.vector_input", 0, 0, layer=trees.id())
    att = add("qnodes.field_attribute", 0, 200, name="species")
    txt = add("qnodes.string", 0, 330, value="oak")
    cmp_ = add("qnodes.field_compare", 280, 200, operation="=")
    sw = add("qnodes.field_switch", 540, 200, if_true=7.0, if_false=3.0)
    buf = add("native:buffer", 820, -20)
    cat = add("qnodes.style_categorized", 1160, 0, field="species", colours="Spectral")
    v = add("qnodes.viewer", 1480, 20)
    c = g.connect
    c(att, "field", cmp_, "a")
    c(txt, "value", cmp_, "b")
    c(cmp_, "field", sw, "condition")
    c(sw, "field", buf, "DISTANCE")
    c(tr, "layer", buf, "INPUT")
    c(buf, "OUTPUT", cat, "layer")
    c(cat, "layer", v, "layer")
    s._rebuild()
    sample(SamplingMode.NONE)
    run()
    shot("04-fields-graph")
    zoom = QgsRectangle(X0 + 300, Y0 + 300, X0 + 600, Y0 + 500)
    map_shot("04-fields-map", [viewer_layer(v)], zoom)

# ---- 5: numbered point grid ----------------------------------------------------------------
if scene("grid"):
    print("grid")
    clear()
    dock.graph_bar.set_tab_name(0, "Numbered grid")
    hs = add("qnodes.number", 0, 0, value=20.0)
    vs = add("qnodes.number", 0, 140, value=20.0)
    grid = add(
        "native:creategrid",
        300,
        -40,
        TYPE=0,
        EXTENT=f"{X0},{X0 + 200},{Y0},{Y0 + 100} [EPSG:2056]",
        CRS="EPSG:2056",
    )
    half_h = add("qnodes.math", 300, 280, operation="multiply", b=0.5)
    half_v = add("qnodes.math", 300, 420, operation="multiply", b=0.5)
    tl = add("native:translategeometry", 640, 220)
    mrg = add("native:mergevectorlayers", 960, 40, CRS="EPSG:2056")
    inc = add(
        "native:addautoincrementalfield",
        1260,
        20,
        FIELD_NAME="nr",
        START=1,
        SORT_EXPRESSION="round(-$y, 2) + $x / 1e9",
        SORT_ASCENDING=True,
    )
    sty = add("qnodes.style_single", 1600, 0, colour="#ff2e7d32", size=1.6)
    lab = add("qnodes.labels_simple", 1900, 40, field="nr", size=8.0)
    v = add("qnodes.viewer", 2200, 60)
    c = g.connect
    c(hs, "value", grid, "HSPACING")
    c(vs, "value", grid, "VSPACING")
    c(hs, "value", half_h, "a")
    c(vs, "value", half_v, "a")
    c(grid, "OUTPUT", tl, "INPUT")
    c(half_h, "value", tl, "DELTA_X")
    c(half_v, "value", tl, "DELTA_Y")
    c(grid, "OUTPUT", mrg, "LAYERS")
    c(tl, "OUTPUT", mrg, "LAYERS")
    c(mrg, "OUTPUT", inc, "INPUT")
    c(inc, "OUTPUT", sty, "layer")
    c(sty, "layer", lab, "layer")
    c(lab, "layer", v, "layer")
    s._rebuild()
    sample(SamplingMode.NONE)
    run()
    shot("05-grid-graph")
    map_shot("05-grid-map", [viewer_layer(v)], size=(900, 520))

# ---- 6: groups and frames ------------------------------------------------------------------
if scene("groups"):
    print("groups")
    clear()
    dock.graph_bar.set_tab_name(0, "Tree cover")
    tr = add("qnodes.vector_input", 0, 0, layer=trees.id())
    num = add("qnodes.number", 0, 170, value=6.0)
    buf = add("native:buffer", 300, -20)
    dis = add("native:dissolve", 640, -20)
    pa = add("qnodes.vector_input", 640, 300, layer=parcels.id())
    inter = add("native:intersection", 960, 100)
    v = add("qnodes.viewer", 1300, 120)
    ex = add("qnodes.export", 1300, 300, path="D:/data/tree_cover.gpkg")
    c = g.connect
    c(num, "value", buf, "DISTANCE")
    c(tr, "layer", buf, "INPUT")
    c(buf, "OUTPUT", dis, "INPUT")
    c(dis, "OUTPUT", inter, "INPUT")
    c(pa, "layer", inter, "OVERLAY")
    c(inter, "OUTPUT", v, "layer")
    c(inter, "OUTPUT", ex, "layer")
    s._rebuild()
    pump()
    s.clearSelection()
    for nid in (buf, dis):
        s.node_items[nid].setSelected(True)
    grp = s.group_selected()
    s.rename_group(grp, "Crown buffers")
    pump()
    s.clearSelection()
    for nid in (tr, num, grp.node.id):
        s.node_items[nid].setSelected(True)
    f = s.add_frame(edit_title=False)
    s.set_frame(f.frame.id, title="Tree crowns")
    s.set_color([s.frame_items[f.frame.id]], "green")
    sample(SamplingMode.REGION)
    run()
    shot("06-groups-graph")

# ---- 7: export: run full -------------------------------------------------------------------
if scene("export"):
    print("export")
    out = os.path.join(WORK, "out")
    os.makedirs(out, exist_ok=True)
    clear()
    dock.graph_bar.set_tab_name(0, "Tree cover")
    tr = add("qnodes.vector_input", 0, 0, layer=trees.id())
    buf = add("native:buffer", 300, -20, DISTANCE=6.0)
    dis = add("native:dissolve", 640, -20)
    v = add("qnodes.viewer", 980, -40)
    ex = add("qnodes.export", 980, 120, path=os.path.join(out, "tree_cover.gpkg").replace("\\", "/"))
    c = g.connect
    c(tr, "layer", buf, "INPUT")
    c(buf, "OUTPUT", dis, "INPUT")
    c(dis, "OUTPUT", v, "layer")
    c(dis, "OUTPUT", ex, "layer")
    s._rebuild()
    run(RunMode.FULL)
    shot("07-export-graph")

dock.shutdown()
QgsProject.instance().clear()
app.exitQgis()
shutil.rmtree(WORK, ignore_errors=True)
