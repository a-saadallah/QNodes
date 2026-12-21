"""The WhiteboxTools node pack with the real program: a hydrology chain on a small DEM, raster
math with a number, a tool that changes its input (it gets a copy: the user's file stays as it
is), a report, and a preview run on sampled data.

Needs WhiteboxTools: set QNODES_WHITEBOX to whitebox_tools[.exe] (CI downloads it). Without
it the test is skipped. The path is given to the run directly: QGIS settings are not touched."""

import gc
import importlib.util
import os
import sys
import tempfile
import time
from pathlib import Path

EXE = os.environ.get("QNODES_WHITEBOX", "")
if not EXE or not os.path.isfile(EXE):
    print("SKIPPED: set QNODES_WHITEBOX to whitebox_tools to run this test")
    sys.exit(0)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "qnodes", os.path.join(_ROOT, "__init__.py"), submodule_search_locations=[_ROOT]
)
sys.modules["qnodes"] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sys.modules["qnodes"])
sys.path.append("/usr/share/qgis/python/plugins")
from osgeo import gdal, osr
from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsVectorFileWriter,
    QgsVectorLayer,
)

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()

from qgis.PyQt.QtCore import QPointF, QVariant

from qnodes.core.engine import RunMode
from qnodes.core.sampling import SamplingMode
from qnodes.qgis_nodes import build_registry
from qnodes.ui import dock as dock_module
from qnodes.ui.dock import QNodesDock

# As a user sets it: the unzipped download folder (QNodes finds the program inside). Runs read
# the tool paths here, not from QGIS settings.
UNZIPPED = os.path.dirname(os.path.dirname(EXE))
dock_module.tool_config = lambda: {"whitebox_tools": UNZIPPED}

TMP = Path(tempfile.mkdtemp(prefix="qnodes_wbt_"))


def pump(n=10):
    for _ in range(n):
        app.processEvents()


# a 60 x 60 DEM sloping to the east (1 m cells), with a 3 m pit in the middle
N = 60
dem_path = str(TMP / "dem.tif")
ds = gdal.GetDriverByName("GTiff").Create(dem_path, N, N, 1, gdal.GDT_Float32)
ds.SetGeoTransform((2600000, 1, 0, 1200000 + N, 0, -1))
srs = osr.SpatialReference()
srs.ImportFromEPSG(2056)
ds.SetProjection(srs.ExportToWkt())
rows = [[100.0 - 0.5 * x + 0.1 * abs(y - N / 2) for x in range(N)] for y in range(N)]
for y in range(28, 32):
    for x in range(28, 32):
        rows[y][x] -= 3.0
band = ds.GetRasterBand(1)
band.WriteRaster(0, 0, N, N, b"".join(__import__("struct").pack(f"{N}f", *r) for r in rows))
band.SetNoDataValue(-9999)
ds = None
dem = QgsRasterLayer(dem_path, "DEM")
assert dem.isValid()
QgsProject.instance().addMapLayer(dem)

# a shapefile with two squares (4 and 9 m2): Polygon Area must not change it
mem = QgsVectorLayer("Polygon?crs=EPSG:2056", "Squares", "memory")
mem.dataProvider().addAttributes([QgsField("name", QVariant.String)])
mem.updateFields()
for name, side in (("small", 2), ("big", 3)):
    f = QgsFeature(mem.fields())
    f.setGeometry(
        QgsGeometry.fromPolygonXY(
            [
                [
                    QgsPointXY(2600010, 1200010),
                    QgsPointXY(2600010 + side, 1200010),
                    QgsPointXY(2600010 + side, 1200010 + side),
                    QgsPointXY(2600010, 1200010 + side),
                ]
            ]
        )
    )
    f.setAttributes([name])
    mem.dataProvider().addFeatures([f])
shp = str(TMP / "squares.shp")
opts = QgsVectorFileWriter.SaveVectorOptions()
opts.driverName = "ESRI Shapefile"
QgsVectorFileWriter.writeAsVectorFormatV3(mem, shp, QgsProject.instance().transformContext(), opts)
del mem  # a layer owned by Python must go before QGIS shuts down
squares = QgsVectorLayer(shp, "Squares", "ogr")
assert squares.isValid() and squares.featureCount() == 2
QgsProject.instance().addMapLayer(squares)
shp_before = {p.name: p.read_bytes() for p in TMP.glob("squares.*")}

reg = build_registry()
for type_id in (
    "whitebox.fill_depressions",
    "whitebox.d8_flow_accumulation",
    "whitebox.add",
    "whitebox.polygon_area",
):
    assert type_id in reg, type_id

dock = QNodesDock(None, reg)
dock.confirm_trust = lambda tab, found: True
_real_log = dock._log


def _log(message, *args, **kwargs):  # retries show in the test output
    if "once more" in str(message):
        print("run log:", message)
    return _real_log(message, *args, **kwargs)


dock._log = _log
dock.show()
dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(SamplingMode.NONE.value))
pump()
s = dock.scene
g = s.graph


def add(type_id, x, y, **values):
    return s.add_node(type_id, QPointF(x, y), values or None).node.id


src = add("qnodes.raster_input", 0, 0, layer=dem.id())
fill = add("whitebox.fill_depressions", 300, 0)
acc = add("whitebox.d8_flow_accumulation", 600, 0)
ten = add("qnodes.number", 300, 400, value=10.0)
plus = add("whitebox.add", 600, 300)
vec = add("qnodes.vector_input", 0, 600, layer=squares.id())
area = add("whitebox.polygon_area", 300, 600)
stats = add("whitebox.raster_summary_stats", 600, 900)
views = {name: add("qnodes.viewer", 900, 300 * i) for i, name in enumerate(("acc", "plus", "area"))}
for a, b, c, d in [
    (src, "layer", fill, "dem"),
    (fill, "output", acc, "input"),
    (acc, "output", views["acc"], "layer"),
    (fill, "output", plus, "input1"),
    (ten, "value", plus, "input2"),
    (plus, "output", views["plus"], "layer"),
    (vec, "layer", area, "input"),
    (area, "result", views["area"], "layer"),
    (src, "layer", stats, "input"),
]:
    g.connect(a, b, c, d)
s._rebuild()


def run_and_wait(mode):
    dock.run(mode)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 180:
        pump()
        time.sleep(0.05)
    pump(20)


def result(name):
    return QgsProject.instance().mapLayer(dock.viewer_layers[(dock.active.id, views[name])])


def stats_of(layer):
    from qgis.core import Qgis

    full = getattr(Qgis, "RasterBandStatistic", None)
    flags = (
        full.All
        if full is not None
        else __import__("qgis.core", fromlist=["QgsRasterBandStats"]).QgsRasterBandStats.All
    )
    return layer.dataProvider().bandStatistics(1, flags)


run_and_wait(RunMode.FULL)
errors = {n: i.error for n, i in s.node_items.items() if i.status == "error"}
assert not errors, errors

acc_layer = result("acc")
assert acc_layer.isValid() and acc_layer.width() == N
st = stats_of(acc_layer)
assert st.maximumValue > N, st.maximumValue  # water gathers: more than one row of cells
print("flow accumulation max:", st.maximumValue)
plus_layer = result("plus")
st_plus, st_dem = stats_of(plus_layer), stats_of(dem)
assert abs(st_plus.maximumValue - (st_dem.maximumValue + 10)) < 0.01, (
    st_plus.maximumValue,
    st_dem.maximumValue,
)
pit = QgsPointXY(2600000 + 29.5, 1200000 + N - 29.5)  # the middle of the pit
dem_pit = dem.dataProvider().sample(pit, 1)[0]
plus_pit = plus_layer.dataProvider().sample(pit, 1)[0]
assert plus_pit > dem_pit + 10 + 1, (dem_pit, plus_pit)  # filled (about 1.5 m) before adding 10

area_layer = result("area")
names = [f.name() for f in area_layer.fields()]
assert "AREA" in names, names
assert sorted(round(f["AREA"]) for f in area_layer.getFeatures()) == [4, 9]
after = {p.name: p.read_bytes() for p in TMP.glob("squares.*")}
assert after == shp_before, "the user's shapefile was changed"
assert [f.name() for f in QgsVectorLayer(shp, "x", "ogr").fields()] == ["name"]

# the report: the tool's console text
s.request_run_node(stats)
t0 = time.time()
while (dock.task is not None or s.node_items[stats].status in (None, "running")) and time.time() - t0 < 60:
    pump()
    time.sleep(0.05)
pump(10)
assert s.node_items[stats].status in ("ok", "cached"), s.node_items[stats].error
report = [o["report"] for o, _ in dock.engine.cache.entries() if o and "report" in o]
assert report and "average" in report[-1].lower(), report

# a preview run on sampled data (a share of the DEM)
dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(SamplingMode.REGION.value))
pump()
run_and_wait(RunMode.PREVIEW)
errors = {n: i.error for n, i in s.node_items.items() if i.status == "error"}
assert not errors, errors
assert result("acc").width() < N, result("acc").width()

dock.shutdown()
QgsProject.instance().clear()
pump()
# As in QGIS: the plugin's editor is gone before QGIS shuts down (unload, then the main
# window); file layers of external tools must not outlive QGIS.
dock = s = g = None  # drop the editor
gc.collect()  # the editor's signal connections form cycles: collect them now
pump()
app.exitQgis()
print("OK")
