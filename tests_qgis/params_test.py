"""Processing compatibility test, run inside QGIS (CI Docker images, or locally
with QGIS's Python: python-qgis-ltr.bat tests_qgis/params_test.py).

Checks that every algorithm QGIS offers becomes a node, that every kind of
parameter maps to the right socket/editor, that values survive JSON, and runs
graphs with: multi-input layers, the field calculator, data-defined values
(stored and linked), a layer as extent, field mapping (Refactor fields),
aggregates, the raster calculator on a preview and a full run, and a
main-thread-only algorithm called from a background run. Finally opens the
parameter panel and the field picker on upstream results.
"""

import importlib.util
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The repository root is the plugin; import it as package "qnodes".
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "qnodes", os.path.join(_ROOT, "__init__.py"), submodule_search_locations=[_ROOT]
)
sys.modules["qnodes"] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sys.modules["qnodes"])
from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsRasterLayer,
    QgsRectangle,
    QgsReferencedRectangle,
    QgsVectorLayer,
)

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()
from qgis.PyQt.QtCore import QDateTime
from qgis.PyQt.QtGui import QColor

from qnodes.core import Engine, Graph, RunMode, SamplingMode, SamplingSettings, SocketType, Status
from qnodes.qgis_nodes import build_registry, processing_nodes, qvalues

T = SocketType
registry = build_registry()
algs = {a.id(): a for a in QgsApplication.processingRegistry().algorithms()}


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


# ---- 1. coverage: every algorithm QGIS offers is a node ----------------------------
def offered(alg):
    in_toolbox = not processing_nodes._alg_flag(alg, "HideFromToolbox")
    in_modeler = not processing_nodes._alg_flag(alg, "HideFromModeler")
    deprecated_hidden = processing_nodes._alg_flag(alg, "Deprecated") and not in_toolbox
    return (in_toolbox or in_modeler) and not deprecated_hidden


missing = [
    i
    for i, a in algs.items()
    if offered(a) and i not in processing_nodes.SKIP_ALGORITHMS and i not in registry
]
check(not missing, f"algorithms without a node: {missing}")
for must in [
    "native:fieldcalculator",
    "native:refactorfields",
    "native:aggregate",
    "native:mergevectorlayers",
    "native:cellstatistics",
    "gdal:merge",
    "gdal:rastercalculator",
    "qgis:tininterpolation",
    "qgis:executesql",
]:
    if must in algs:  # algorithms vary between QGIS versions
        check(must in registry, f"{must} missing")
print(f"coverage: {len(registry)} node types, every offered algorithm present")

# ---- 2. parameter mapping ------------------------------------------------------------
merge = registry.get("native:mergevectorlayers").input("LAYERS")
check(merge.multi and merge.type == T.VECTOR, merge)
field = registry.get("native:extractbyattribute").input("FIELD")
check(field.meta["widget"] == "field" and field.meta["parent"] == "INPUT", field.meta)
dist = registry.get("native:buffer").input("DISTANCE")
check(dist.meta.get("dynamic") and "string" in dist.meta["accepts"], dist.meta)
fm = registry.get("native:refactorfields").input("FIELDS_MAPPING")
check(fm.meta.get("widget") == "processing" and fm.meta.get("no_socket"), fm.meta)
check(registry.get("native:creategrid").input("EXTENT").meta["widget"] == "extent", "extent widget")
check(registry.get("native:reprojectlayer").input("TARGET_CRS").meta["widget"] == "crs", "crs widget")
print("parameter mapping ok")

# ---- 3. values survive JSON ----------------------------------------------------------
crs = QgsCoordinateReferenceSystem("EPSG:3857")
samples = [
    QgsProperty.fromExpression('"height" * 2'),
    QgsProperty.fromField("height"),
    QgsReferencedRectangle(QgsRectangle(0, 0, 10, 5), crs),
    crs,
    QColor("#80ff0000"),
    QgsGeometry.fromWkt("POINT (1 2)"),
    QDateTime.fromString("2026-01-02T03:04:05", "yyyy-MM-ddTHH:mm:ss"),
    [{"name": "a", "type": 10, "expression": '"x"'}],
]
for value in samples:
    import json

    stored = json.loads(json.dumps(qvalues.encode(value)))
    back = qvalues.decode(stored)
    if isinstance(value, QgsProperty):
        check(back == value, f"{value} -> {stored} -> {back}")
print("value codec ok")

# ---- test data -------------------------------------------------------------------------
pts = QgsVectorLayer("Point?crs=EPSG:3857&field=height:double&field=name:string", "pts", "memory")
feats = []
for i in range(200):
    f = QgsFeature(pts.fields())
    f.setAttributes([float(i % 10), f"p{i}"])
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i * 10.0, (i % 20) * 10.0)))
    feats.append(f)
pts.dataProvider().addFeatures(feats)
pts2 = QgsVectorLayer("Point?crs=EPSG:3857&field=height:double&field=name:string", "pts2", "memory")
pts2.dataProvider().addFeatures(feats[:50])

tmp = tempfile.mkdtemp(prefix="qnodes_params_")
from osgeo import gdal, osr

dem_path = os.path.join(tmp, "dem.tif")
ds = gdal.GetDriverByName("GTiff").Create(dem_path, 100, 100, 1, gdal.GDT_Float32)
ds.SetGeoTransform([0, 20, 0, 2000, 0, -20])
srs = osr.SpatialReference()
srs.ImportFromEPSG(3857)
ds.SetProjection(srs.ExportToWkt())
ds.GetRasterBand(1).Fill(3.0)
ds = None
dem = QgsRasterLayer(dem_path, "dem")
check(dem.isValid(), "dem")
QgsProject.instance().addMapLayers([pts, pts2, dem])

from qnodes.qgis_nodes import runtime

engine = Engine(registry)


def run(g, mode=RunMode.FULL, sampling=None):
    res = engine.evaluate(g, mode=mode, sampling=sampling, resources=runtime.prepare_resources(g))
    errors = {n: r.error for n, r in res.items() if r.status == Status.ERROR}
    check(not errors, errors)
    return res


def layer_input(g, layer):
    kind = "qnodes.raster_input" if isinstance(layer, QgsRasterLayer) else "qnodes.vector_input"
    return g.add_node(kind, values={"layer": layer.id()})


# ---- 4. graphs ---------------------------------------------------------------------------
g = Graph(registry)
a, b = layer_input(g, pts), layer_input(g, pts2)
m = g.add_node("native:mergevectorlayers")
g.connect(a.id, "layer", m.id, "LAYERS")
g.connect(b.id, "layer", m.id, "LAYERS")
calc = g.add_node(
    "native:fieldcalculator",
    values={"FIELD_NAME": "double_h", "FIELD_TYPE": 0, "FORMULA": '"height" * 2'},
)
g.connect(m.id, "OUTPUT", calc.id, "INPUT")
buf = g.add_node("native:buffer", values={"DISTANCE": qvalues.expression_property('"height" + 1')})
g.connect(calc.id, "OUTPUT", buf.id, "INPUT")
text = g.add_node("qnodes.string", values={"value": '"double_h" / 2 + 1'})
buf2 = g.add_node("native:buffer")
g.connect(calc.id, "OUTPUT", buf2.id, "INPUT")
g.connect(text.id, "value", buf2.id, "DISTANCE")  # an expression linked into a data-defined value
grid = g.add_node("native:creategrid", values={"TYPE": 2, "HSPACING": 100, "VSPACING": 50})
g.connect(a.id, "layer", grid.id, "EXTENT")  # a layer used as extent
g.connect(a.id, "layer", grid.id, "CRS")
refactor = g.add_node(
    "native:refactorfields",
    values={
        "FIELDS_MAPPING": [
            {"expression": '"name"', "length": 0, "name": "label", "precision": 0, "type": 10},
            {"expression": '"height" * 10', "length": 0, "name": "h10", "precision": 2, "type": 6},
        ]
    },
)
g.connect(calc.id, "OUTPUT", refactor.id, "INPUT")
agg = g.add_node(
    "native:aggregate",
    values={
        "GROUP_BY": "NULL",
        "AGGREGATES": [
            {
                "aggregate": "sum",
                "delimiter": ",",
                "input": '"height"',
                "length": 0,
                "name": "total",
                "precision": 0,
                "type": 6,
            },
        ],
    },
)
g.connect(m.id, "OUTPUT", agg.id, "INPUT")
r = run(g)
merged = r[m.id].outputs["OUTPUT"]
check(merged.featureCount() == 250, merged.featureCount())
c = r[calc.id].outputs["OUTPUT"]
f0 = next(c.getFeatures())
check(f0["double_h"] == f0["height"] * 2, "field calculator")
b1 = next(r[buf.id].outputs["OUTPUT"].getFeatures())
check(
    abs(b1.geometry().area() - 3.1416 * (f0["height"] + 1) ** 2) < 0.1 * (f0["height"] + 1) ** 2 + 1,
    "data-defined",
)
b2 = next(r[buf2.id].outputs["OUTPUT"].getFeatures())
check(b2.geometry().area() > 3.0, "linked expression")
gl = r[grid.id].outputs["OUTPUT"]
check(gl.featureCount() > 10 and gl.crs().authid() == "EPSG:3857", gl.featureCount())
rf = r[refactor.id].outputs["OUTPUT"]
check(rf.fields().names() == ["label", "h10"], rf.fields().names())
ag = next(r[agg.id].outputs["OUTPUT"].getFeatures())
check(
    ag["total"] == sum(float(i % 10) for i in range(200)) + sum(float(i % 10) for i in range(50)), ag["total"]
)
print("vector graph ok: merge, field calculator, data-defined, extent/CRS from layer, refactor, aggregate")

# raster calculator: the expression names the layer; previews keep the name
if "native:rastercalc" in registry:
    g = Graph(registry)
    d = layer_input(g, dem)
    rc = g.add_node("native:rastercalc", values={"EXPRESSION": '"dem@1" * 2'})
    g.connect(d.id, "layer", rc.id, "LAYERS")
    for mode, sampling in [
        (RunMode.FULL, None),
        (
            RunMode.PREVIEW,
            SamplingSettings(
                SamplingMode.REGION, fraction=0.25, region=(0, 0, 1000, 1000), region_crs="EPSG:3857"
            ),
        ),
    ]:
        r = run(g, mode, sampling)
        out = r[rc.id].outputs["OUTPUT"]
        out = out if isinstance(out, QgsRasterLayer) else QgsRasterLayer(out, "out")
        stats = out.dataProvider().bandStatistics(1)
        check(abs(stats.maximumValue - 6.0) < 1e-6, (mode, stats.maximumValue))
    print("raster calculator ok (full and preview)")
else:
    print("raster calculator: not in this QGIS, skipped")

# ---- 4b. results get the project CRS where Processing would use it ---------------------
# Runs have no project, so "ProjectCrs" defaults and extents/points typed without a CRS
# used to give results an unknown CRS (in the right place).
from qnodes.qgis_nodes.processing_nodes import with_project_crs

project = QgsProject.instance()
saved_crs = project.crs()
project.setCrs(QgsCoordinateReferenceSystem("EPSG:25832"))
g = Graph(registry)
plain = g.add_node(
    "native:creategrid", values={"EXTENT": "587000,587100,5511300,5511400", "HSPACING": 50, "VSPACING": 50}
)
unknown = g.add_node(
    "native:creategrid",
    values={"EXTENT": "587000,587100,5511300,5511400 [Unknown CRS]", "HSPACING": 50, "VSPACING": 50},
)
chosen = g.add_node(
    "native:creategrid",
    values={"EXTENT": "8,9,49,50 [EPSG:4326]", "HSPACING": 0.5, "VSPACING": 0.5, "CRS": "EPSG:4326"},
)
r = run(g)
for node, expected in ((plain, "EPSG:25832"), (unknown, "EPSG:25832"), (chosen, "EPSG:4326")):
    got = r[node.id].outputs["OUTPUT"].crs().authid()
    check(got == expected, (node.values, got))
pt_sdef = next((s for t in registry for s in t.inputs if s.meta.get("processing_type") == "point"), None)
if pt_sdef is not None:
    p25832 = with_project_crs(pt_sdef, "587000,5511300", project.crs())
    check(p25832.crs().authid() == "EPSG:25832" and p25832.x() == 587000, p25832)
project.setCrs(saved_crs)
print("project CRS ok: ProjectCrs defaults, extents and points without a CRS")

# ---- 5. main-thread algorithm from a background run ---------------------------------
from qnodes.ui.dock import QNodesDock

dock = QNodesDock(None, registry)
if "qgis:executesql" in registry:
    g = Graph(registry)
    a = layer_input(g, pts)
    sql = g.add_node(
        "qgis:executesql",
        values={"INPUT_QUERY": "select * from input1 where height > 5"},
    )
    g.connect(a.id, "layer", sql.id, "INPUT_DATASOURCES")
    viewer = g.add_node("qnodes.viewer")  # runs are made for outputs
    g.connect(sql.id, "OUTPUT", viewer.id, "layer")
    check(g.effective_policy(sql.id).value == "manual", "NoThreading algorithms are manual")
    dock.scene.set_graph(g)
    dock.run(RunMode.FULL)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 60:
        app.processEvents()
        time.sleep(0.02)
    for _ in range(20):
        app.processEvents()
    item = dock.scene.node_items[sql.id]
    check(item.status == "ok", (item.status, item.error))
    print("main-thread algorithm ok (background run)")
else:
    print("main-thread algorithm: qgis:executesql not in this QGIS, skipped")

# ---- 6. parameter panel and field picker on upstream results -------------------------
from qnodes.ui import pickers
from qnodes.ui.params_dialog import ParametersDialog

g = Graph(registry)
a = layer_input(g, pts)
calc = g.add_node("native:fieldcalculator", values={"FIELD_NAME": "z", "FIELD_TYPE": 0, "FORMULA": "1"})
g.connect(a.id, "layer", calc.id, "INPUT")
ex = g.add_node("native:extractbyattribute", values={"OPERATOR": 2, "VALUE": "0"})
g.connect(calc.id, "OUTPUT", ex.id, "INPUT")
rf = g.add_node("native:refactorfields")
g.connect(calc.id, "OUTPUT", rf.id, "INPUT")
dock.scene.set_graph(g)
scene = dock.scene
# Nothing feeds an output, so nothing has run. The field picker previews the
# upstream chain on demand to learn its fields.
check(dock.task is None and not scene.schemas, "no output connected: nothing ran")
pickers.pick_field(
    scene, scene.node_items[ex.id], registry.get("native:extractbyattribute").input("FIELD"), None
)


def wait_for_dock():
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 60:
        app.processEvents()
        time.sleep(0.02)
    for _ in range(20):
        app.processEvents()


check(dock.task is not None, "picker started a preview of the upstream node")
wait_for_dock()
check((calc.id, "OUTPUT") in scene.schemas, "upstream fields known after the picker's run")
check(scene.node_items[ex.id].status is None, "the picker's run does not run the node itself")
dock.run(RunMode.PREVIEW, [rf.id])  # "Run node" on the refactor node
wait_for_dock()
ups = scene.upstream_layers(ex.id, "INPUT")
check(ups and ups[0].fields().names() == ["height", "name", "z"], [lyr.fields().names() for lyr in ups])
check(ups[0].featureCount() > 0, "sample features for expression previews")
check(scene.upstream_layers(calc.id, "INPUT")[0] is pts, "input node gives its project layer")
layer = pickers._parent_layer(
    scene, scene.node_items[ex.id], registry.get("native:extractbyattribute").input("FIELD")
)
check(layer is not None and "z" in layer.fields().names(), "field picker sees the computed field")

dlg = ParametersDialog(scene, scene.node_items[rf.id])
mapping = dlg.panel.wrappers["FIELDS_MAPPING"].parameterValue()
check([m["name"] for m in mapping] == ["height", "name", "z"], mapping)
check(not dlg.panel.wrappers["INPUT"].wrappedWidget().isEnabled(), "linked input is read-only")
dlg.accept()
dlg.deleteLater()
stored = scene.graph.nodes[rf.id].values["FIELDS_MAPPING"]
check([m["name"] for m in stored] == ["height", "name", "z"], stored)
import json

json.dumps(scene.graph.to_dict())  # everything stored is JSON

dlg = ParametersDialog(scene, scene.node_items[ex.id])
w = dlg.panel.wrappers["FIELD"]
w.setParameterValue("z", dlg.panel.processing_context)
dlg.accept()
check(scene.graph.nodes[ex.id].values["FIELD"] == "z", scene.graph.nodes[ex.id].values)
print("parameter panel ok")
dlg.deleteLater()

# The panel keeps only a pointer to its algorithm. A change that makes QGIS recompute
# other values (IDW: extent -> output raster size) used to reach a freed algorithm and
# crash with "Access violation - no RTTI data".
if "qgis:idwinterpolation" in registry:
    import gc

    from qgis.gui import QgsExtentWidget
    from qgis.PyQt import sip
    from qgis.PyQt.QtCore import QPointF

    from qnodes.ui import params_dialog

    idw = scene.add_node("qgis:idwinterpolation", QPointF(0, 900))
    dlg = ParametersDialog(scene, idw)
    gc.collect()
    dlg.panel.wrappers["INTERPOLATION_DATA"].setValue(f"{pts.source()}::~::0::~::0::~::0")
    extent = sip.cast(dlg.panel.wrappers["EXTENT"].wrappedWidget(), QgsExtentWidget)
    extent.setOutputExtentFromLayer(pts)  # what "Calculate from Layer" does
    for _ in range(10):
        app.processEvents()
    check("EPSG:3857" in str(dlg.panel.wrappers["EXTENT"].parameterValue()), "extent taken from the layer")
    dlg.accept()
    check(
        "EPSG:3857" in str(scene.graph.nodes[idw.node.id].values.get("EXTENT")),
        scene.graph.nodes[idw.node.id].values,
    )
    dlg.deleteLater()
    dlg = None
    from qgis.PyQt.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # QGIS's event loop does this
    for _ in range(10):
        app.processEvents()
    check(not params_dialog._ALIVE, "algorithm released after the dialog is gone")
    print("IDW extent from layer ok")

# --- field calculator: "Field name" lists the input's fields, and takes over their type ---
if "native:fieldcalculator" in registry:
    from qgis.core import QgsField
    from qgis.PyQt.QtCore import QPointF

    from qnodes.ui import pickers

    fc_type = registry.get("native:fieldcalculator")
    name_def = fc_type.input("FIELD_NAME")
    check(
        name_def.meta.get("widget") == "field_name" and name_def.meta.get("parent") == "INPUT",
        "field name picker",
    )
    choices = fc_type.input("FIELD_TYPE").meta["choices"]

    def qfield(kind):
        f = QgsField("f")
        f.setType(kind)
        return f

    from qgis.PyQt.QtCore import QVariant

    expect = {
        QVariant.Double: "decimal",
        QVariant.Int: "integer",
        QVariant.String: "text",
        QVariant.Date: "date",
    }
    for kind, word in expect.items():
        i = pickers.field_type_choice(choices, qfield(kind))
        check(i is not None and str(choices[i]).lower().startswith(word), f"type {word}: {i}")
    i = pickers.field_type_choice(choices, qfield(QVariant.DateTime))
    check(
        i is not None and "time" in str(choices[i]).lower() and "date" in str(choices[i]).lower(),
        "date & time",
    )

    calc_src = QgsVectorLayer(
        "Point?crs=EPSG:25832&field=name:string(30)&field=height:double(10,2)", "Calc", "memory"
    )
    QgsProject.instance().addMapLayer(calc_src)
    calc_tab = dock.new_graph()
    vin = dock.scene.add_node("qnodes.vector_input", QPointF(0, 0), {"layer": calc_src.id()})
    calc = dock.scene.add_node("native:fieldcalculator", QPointF(300, 0))
    dock.scene.graph.connect(vin.node.id, "layer", calc.node.id, "INPUT")
    picked = {"name": "height"}

    class FakeMenu(pickers.QMenu):
        def exec(self, *args):
            listed = [a.data() for a in self.actions() if a.data()]
            picked["listed"] = listed
            return next(a for a in self.actions() if a.data() == picked["name"])

    real_menu, pickers.QMenu = pickers.QMenu, FakeMenu
    try:
        pickers.pick_field_name(dock.scene, calc, name_def, None)
    finally:
        pickers.QMenu = real_menu
    values = dock.scene.graph.nodes[calc.node.id].values
    print(
        "field name picker:",
        picked["listed"],
        {k: values.get(k) for k in ("FIELD_NAME", "FIELD_TYPE", "FIELD_LENGTH", "FIELD_PRECISION")},
    )
    check(picked["listed"] == ["name", "height"], "lists the fields of the input")
    check(
        values["FIELD_NAME"] == "height" and str(choices[values["FIELD_TYPE"]]).lower().startswith("decimal"),
        "type taken over",
    )
    check(values["FIELD_LENGTH"] == 10 and values["FIELD_PRECISION"] == 2, "length and precision taken over")
    dock.scene.undo_stack.undo()
    check(dock.scene.graph.nodes[calc.node.id].values.get("FIELD_NAME") in (None, ""), "one undo step")
    dock.delete_graph(dock.tabs.index(calc_tab), confirm=False)
    print("field calculator field name ok")

# Layers must be freed before QGIS shuts down.
for _name in ("dlg", "w", "ups", "layer", "merged", "c", "gl", "rf", "ag", "out", "r"):
    globals().pop(_name, None)
runtime.dispose(engine)
dock.shutdown()
dock.deleteLater()
QgsProject.instance().clear()
for _ in range(5):
    app.processEvents()
app.exitQgis()
print("OK")
