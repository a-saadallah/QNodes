"""PDAL pipeline nodes with the real pdal program: a small point cloud with ground, a
building and noise runs through Remove outliers → Classify ground → Pipeline → Raster (a
DTM) and Pipeline → Point cloud, each run as one PDAL pipeline. Also a preview run on
sampled points.

Needs the pdal program (it comes with QGIS on Windows and macOS; on Linux the pdal package).
Without it the test is skipped."""

import gc
import glob
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "qnodes", os.path.join(_ROOT, "__init__.py"), submodule_search_locations=[_ROOT]
)
sys.modules["qnodes"] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sys.modules["qnodes"])
sys.path.append("/usr/share/qgis/python/plugins")
from qgis.core import QgsApplication, QgsPointCloudLayer, QgsPointXY, QgsProject

app = QgsApplication([], True)
app.initQgis()

from qnodes.core.manifest import ManifestError
from qnodes.qgis_nodes import pdal_nodes, runtime

try:
    PDAL = pdal_nodes.find_pdal({})
except ManifestError as exc:
    print(f"SKIPPED: {exc}")
    app.exitQgis()
    sys.exit(0)
print("pdal:", PDAL)
from qgis.core import QgsProviderRegistry

if "pdal" not in QgsProviderRegistry.instance().providerList():
    # e.g. the QGIS Docker images: no LAS/LAZ files, no PDAL tools (tests_qgis/copc_test.py runs there)
    print("SKIPPED: this QGIS has no PDAL point cloud provider (it cannot open LAS files)")
    app.exitQgis()
    sys.exit(0)

sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()

from qgis.PyQt.QtCore import QPointF

from qnodes.core.engine import RunMode
from qnodes.core.sampling import SamplingMode
from qnodes.qgis_nodes import build_registry
from qnodes.ui import dock as dock_module
from qnodes.ui.dock import QNodesDock

dock_module.tool_config = lambda: {}  # no PDAL setting: the pdal that comes with QGIS is used
TMP = Path(tempfile.mkdtemp(prefix="qnodes_pdal_"))


def pump(n=10):
    for _ in range(n):
        app.processEvents()


# 40 x 40 m of ground (0.5 m spacing) sloping east, a 10 x 10 m building 8 m high and 5 noise points
X0, Y0 = 2600000.0, 1200000.0
rows = ["X,Y,Z,Classification,ReturnNumber,NumberOfReturns"]
for i in range(80):
    for j in range(80):
        x, y = X0 + i * 0.5, Y0 + j * 0.5
        z = 400.0 + 0.05 * i * 0.5 + 0.03 * ((i * 7 + j * 3) % 5) / 5  # a little roughness
        if 30 <= i < 50 and 30 <= j < 50:
            z += 8.0  # the roof
        rows.append(f"{x},{y},{z:.3f},1,1,1")
for k in range(5):
    rows.append(f"{X0 + 5 + k * 6},{Y0 + 7 + k * 5},{460 + k},1,1,1")
csv = TMP / "points.csv"
csv.write_text("\n".join(rows))
las = TMP / "points.las"
spec = TMP / "make.json"
spec.write_text(
    json.dumps(
        [
            {"type": "readers.text", "filename": str(csv)},
            {"type": "writers.las", "filename": str(las), "a_srs": "EPSG:2056"},
        ]
    )
)
subprocess.run([PDAL, "pipeline", str(spec)], check=True)
N_POINTS = 80 * 80 + 5

cloud = QgsPointCloudLayer(str(las), "Cloud", "pdal")
assert cloud.isValid(), cloud.error().summary()
QgsProject.instance().addMapLayer(cloud)
t0 = time.time()
while runtime.still_indexing(cloud) and time.time() - t0 < 60:  # QGIS writes points.copc.laz
    pump()
    time.sleep(0.05)
assert not runtime.still_indexing(cloud)

reg = build_registry()
for type_id in ("pdal.outliers", "pdal.ground", "pdal.to_raster", "pdal.to_pointcloud", "pdal.custom"):
    assert type_id in reg, type_id
assert "qnodes.pdal_pipeline" in reg.manifests  # the PDAL program row in ⚙ Settings

dock = QNodesDock(None, reg)
dock.confirm_trust = lambda tab, found: True
dock.show()
dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(SamplingMode.NONE.value))
pump()
s = dock.scene
g = s.graph


def add(type_id, x, y, **values):
    return s.add_node(type_id, QPointF(x, y), values or None).node.id


src = add("qnodes.pointcloud_input", 0, 0, layer=cloud.id())
noise = add("pdal.outliers", 300, 0, mean_k=8, multiplier=2.0)
ground = add("pdal.ground", 600, 0, only_ground=True, window=16.0)
dtm = add("pdal.to_raster", 900, 0, resolution=1.0, statistic=1)  # min
pc = add("pdal.to_pointcloud", 600, 400)
views = {name: add("qnodes.viewer", 1200, 300 * i) for i, name in enumerate(("dtm", "pc"))}
for a, b, c, d in [
    (src, "layer", noise, "pipeline"),
    (noise, "pipeline", ground, "pipeline"),
    (ground, "pipeline", dtm, "pipeline"),
    (dtm, "raster", views["dtm"], "layer"),
    (noise, "pipeline", pc, "pipeline"),
    (pc, "pointcloud", views["pc"], "layer"),
]:
    g.connect(a, b, c, d)
s._rebuild()
formula = s.node_items[dtm].formula
assert formula == "points → outliers → ground only", formula
print("on the node:", formula)


def run_and_wait(mode):
    dock.run(mode)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 180:
        pump()
        time.sleep(0.05)
    pump(20)


def result(name):
    return QgsProject.instance().mapLayer(dock.viewer_layers[(dock.active.id, views[name])])


run_and_wait(RunMode.FULL)
errors = {n: i.error for n, i in s.node_items.items() if i.status == "error"}
assert not errors, errors

dtm_layer = result("dtm")
assert dtm_layer.isValid() and 38 <= dtm_layer.width() <= 41, dtm_layer.width()
values = []
for i in range(0, 40, 3):
    for j in range(0, 40, 3):
        v, ok = dtm_layer.dataProvider().sample(QgsPointXY(X0 + i + 0.25, Y0 + j + 0.25), 1)
        if ok and v > -9000:
            values.append(v)
assert values and max(values) < 402.5, max(values)  # no roof, no noise: ground only
assert min(values) > 399.5, min(values)
print(f"DTM {dtm_layer.width()} x {dtm_layer.height()}, {min(values):.2f} … {max(values):.2f}")

pc_layer = result("pc")
assert pc_layer.isValid(), pc_layer.error().summary()
assert pc_layer.source().endswith(".copc.laz" if pdal_nodes.has_stage(PDAL, "writers.copc") else ".laz")
if pc_layer.source().endswith(".copc.laz"):
    # read as it is: the "pdal" provider would index the COPC file again in the background, and
    # removing the layer during that (re-run, closing the graph) crashed QGIS
    assert pc_layer.providerType() == "copc", pc_layer.providerType()
    assert not glob.glob(pc_layer.source()[: -len(".laz")] + ".copc.laz")
count = pc_layer.pointCount()
assert N_POINTS - 10 <= count < N_POINTS, count  # the 5 noise points are gone
print("points after Remove outliers:", count, "of", N_POINTS)

# a stage that fails names itself
bad = add("pdal.classes", 300, 700, classes="ground")
bad_out = add("pdal.to_pointcloud", 600, 700)
g.connect(src, "layer", bad, "pipeline")
g.connect(bad, "pipeline", bad_out, "pipeline")
bad_view = add("qnodes.viewer", 900, 700)
g.connect(bad_out, "pointcloud", bad_view, "layer")
s._rebuild()
run_and_wait(RunMode.FULL)
assert "Keep classes" in (s.node_items[bad].error or ""), s.node_items[bad].error
for n in (bad, bad_out, bad_view):
    g.remove_node(n)
s._rebuild()

# a point cloud QGIS is still indexing: not read during indexing (two indexings of one file
# crash QGIS); the editor runs again by itself when the indexing is done
import shutil

las2 = TMP / "points2.las"
shutil.copy(las, las2)
cloud2 = QgsPointCloudLayer(str(las2), "Cloud 2", "pdal")
QgsProject.instance().addMapLayer(cloud2)
# QGIS 3 starts indexing a moment after the layer is added: wait for it to start (or not)
t0 = time.time()
while runtime.still_indexing(cloud2) is False and time.time() - t0 < 3:
    state = cloud2.dataProvider().indexingState()
    if int(getattr(state, "value", state)) != 0:  # 0: not started yet
        break
    pump()
    time.sleep(0.05)
was_indexing = runtime.still_indexing(cloud2)
g.nodes[src].values["layer"] = cloud2.id()
s._rebuild()
run_and_wait(RunMode.FULL)
if was_indexing:
    print("started while indexing:", s.node_items[src].error)
t0 = time.time()
while (dock._waiting_for_index or dock.task is not None) and time.time() - t0 < 60:
    pump()
    time.sleep(0.05)
pump(20)
errors = {n: i.error for n, i in s.node_items.items() if i.status == "error"}
assert not errors, errors
assert result("pc").pointCount() == count, result("pc").pointCount()
print("after indexing: ran again by itself" if was_indexing else "indexing was already done")

# preview runs on sampled points: PDAL itself thins or crops the input in the run's thread,
# the sample layer is made on the main thread (QGIS's PDAL tools crash QGIS 4 there).
# First let any indexing of the second cloud finish (it may have started during the full run).
t0 = time.time()
while (runtime.still_indexing(cloud2) or dock._waiting_for_index or dock.task) and time.time() - t0 < 60:
    pump()
    time.sleep(0.05)
for mode in (SamplingMode.RANDOM, SamplingMode.REGION):
    dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(mode.value))
    pump()
    run_and_wait(RunMode.PREVIEW)
    errors = {n: i.error for n, i in s.node_items.items() if i.status == "error"}
    assert not errors, errors
    points = result("pc").pointCount()
    assert 0 < points < count / 2, (mode, points)
    print(f"preview points ({mode.value}):", points)

# Point clouds QGIS would have to index (LAS/LAZ without index) are never indexed by QGIS for a
# run or a preview: it does that in the background once the layer is shown, and removing the
# layer before it is done (a re-run, closing the graph) crashed QGIS.
from qnodes.core.registry import NodeContext
from qnodes.core.sampling import SamplingSettings
from qnodes.qgis_nodes import io_nodes


def no_index_next_to(path):
    stem = os.path.splitext(str(path))[0]
    return [p for p in glob.glob(stem + ".copc*") if p != str(path)]


def no_pdal(config):
    raise ManifestError("no pdal program")


real_find_pdal = pdal_nodes.find_pdal
for label, without_pdal in (("PDAL program", False), ("QGIS's own tool", True)):
    fresh = TMP / f"fresh_{int(without_pdal)}.las"
    shutil.copy(las, fresh)
    ctx = NodeContext(SamplingSettings.full(), is_preview=False, temp_dir=str(TMP / "run"), node_id="v")
    if without_pdal:
        pdal_nodes.find_pdal = no_pdal
    try:
        layer = runtime.pointcloud_on_main(str(fresh), "fresh", "pdal", ctx)
        assert layer.isValid() and layer.pointCount() == N_POINTS, layer.pointCount()
        assert io_nodes.needs_indexing(layer)
        path, provider = io_nodes.display_source(layer, ctx)
        shown = runtime.pointcloud_on_main(path, "shown", provider, ctx)
        assert provider == "copc" and path.endswith(".copc.laz"), (provider, path)
        assert shown.isValid() and shown.pointCount() == N_POINTS, shown.pointCount()
        assert not io_nodes.needs_indexing(shown)
        # the Region preview without a PDAL program used QGIS's Filter tool without the expression
        # it needs ("Incorrect parameter value for FILTER_EXPRESSION")
        e = layer.extent()
        region = (e.xMinimum(), e.yMinimum(), e.center().x(), e.center().y())
        crs = layer.crs().authid()
        settings = SamplingSettings(mode=SamplingMode.REGION, region=region, region_crs=crs)
        sample = io_nodes.sample_pointcloud(layer, settings, ctx)
        assert sample.providerType() == "copc", sample.providerType()
        assert 0 < sample.pointCount() < N_POINTS, sample.pointCount()
        quarter = SamplingSettings(mode=SamplingMode.RANDOM, fraction=0.25)
        thinned = io_nodes.sample_pointcloud(layer, quarter, ctx)
        assert thinned.providerType() == "copc" and 0 < thinned.pointCount() < N_POINTS, thinned.pointCount()
        pump(3)
        assert not no_index_next_to(fresh), no_index_next_to(fresh)
        counts = f"{shown.pointCount()}, region {sample.pointCount()}, thinned {thinned.pointCount()}"
        print(f"not indexed, as COPC ({label}): {counts}")
    finally:
        pdal_nodes.find_pdal = real_find_pdal
    layer = shown = sample = thinned = None

# A Processing point cloud tool (LAS by default) writes COPC; a tool that writes nothing (an
# expression QGIS cannot translate, or no points left) is an error, not the old preview.
dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(SamplingMode.NONE.value))
g.nodes[src].values["layer"] = cloud.id()
filt = add("pdal:filter", 300, 900, FILTER_EXPRESSION="Z > 405")  # roof and noise
filt_view = add("qnodes.viewer", 600, 900)
g.connect(src, "layer", filt, "INPUT")
g.connect(filt, "OUTPUT", filt_view, "layer")
s._rebuild()
run_and_wait(RunMode.FULL)
assert not s.node_items[filt].error, s.node_items[filt].error
shown = QgsProject.instance().mapLayer(dock.viewer_layers[(dock.active.id, filt_view)])
assert shown.providerType() == "copc" and shown.source().endswith(".copc.laz"), shown.source()
assert shown.pointCount() == 20 * 20 + 5, shown.pointCount()
for bad_expression in ("Z == 410", "Z > 1000"):  # == is not QGIS syntax; no points left
    g.nodes[filt].values["FILTER_EXPRESSION"] = bad_expression
    s._rebuild()
    run_and_wait(RunMode.FULL)
    assert "no point cloud was written" in (s.node_items[filt].error or ""), s.node_items[filt].error
print("Processing point cloud result: COPC; nothing written is an error")

# a virtual point cloud (.vpc) opens with QGIS's "vpc" provider: "pdal" indexes it in the background
import processing

vpc_path = str(TMP / "both.vpc")
processing.run("pdal:virtualpointcloud", {"LAYERS": [str(las), str(las)], "OUTPUT": vpc_path})
virtual = runtime.pointcloud_on_main(vpc_path, "both", "pdal")
assert virtual.providerType() == "vpc" and virtual.isValid(), virtual.providerType()
assert virtual.pointCount() == 2 * N_POINTS, virtual.pointCount()
pump(2)
assert not glob.glob(str(TMP / "both.*copc*")) and not glob.glob(vpc_path + "-*"), os.listdir(TMP)
virtual = None
print("virtual point cloud: vpc provider, not indexed")
shown = None

dock.shutdown()
QgsProject.instance().clear()
pump()
dock = s = g = None
gc.collect()
pump()
app.exitQgis()
print("OK")
