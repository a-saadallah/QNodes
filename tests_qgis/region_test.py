"""The drawn preview region: draw or take the map view, previews use only the data inside,
shown on the map, saved in the project. Runs inside QGIS (CI: the QGIS Docker images)."""

import importlib.util
import os
import sys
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
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()

from qgis.gui import QgsMapCanvas, QgsMapToolExtent, QgsMapToolPan
from qgis.PyQt.QtCore import QPointF

from qnodes.core.engine import RunMode
from qnodes.core.sampling import SamplingMode
from qnodes.qgis_nodes import build_registry
from qnodes.ui.dock import PROJECT_SCOPE, QNodesDock


def pump(n=10):
    for _ in range(n):
        app.processEvents()


class FakeIface:
    def __init__(self, canvas):
        self.canvas = canvas

    def mapCanvas(self):  # noqa: N802
        return self.canvas

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


canvas = QgsMapCanvas()
canvas.resize(800, 600)
canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:3857"))
canvas.show()
pan = QgsMapToolPan(canvas)
canvas.setMapTool(pan)

# 100 x 100 points, 10 m apart, from (0, 0) to (990, 990)
layer = QgsVectorLayer("Point?crs=EPSG:3857", "Grid", "memory")
feats = []
for i in range(10000):
    f = QgsFeature()
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY((i % 100) * 10, (i // 100) * 10)))
    feats.append(f)
layer.dataProvider().addFeatures(feats)
QgsProject.instance().addMapLayer(layer)

dock = QNodesDock(FakeIface(canvas), build_registry())
dock.show()
pump()
scene = dock.scene
src = scene.add_node("qnodes.vector_input", QPointF(0, 0), {"layer": layer.id()})
viewer = scene.add_node("qnodes.viewer", QPointF(300, 0))
scene.graph.connect(src.node.id, "layer", viewer.node.id, "layer")
scene._rebuild()


def run_and_wait():
    dock.run(RunMode.PREVIEW)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 60:
        pump()
        time.sleep(0.05)
    pump(20)


def preview_count() -> int:
    lid = next(iter(dock.viewer_layers.values()))
    return QgsProject.instance().mapLayer(lid).featureCount()


# no region: the button is there (Preview region is the default mode), nothing drawn
assert SamplingMode(dock.mode_combo.currentData()) == SamplingMode.REGION
assert dock._region_action.isVisible() and not dock.region.is_set
assert dock.sampling().region is None
run_and_wait()
automatic = preview_count()

# draw: the extent tool is active; a rectangle sets the region and the pan tool comes back
dock.draw_region()
assert isinstance(canvas.mapTool(), QgsMapToolExtent) and dock.region_btn.isChecked()
canvas.mapTool().extentChanged.emit(QgsRectangle(-5, -5, 195, 95))  # 20 x 10 points
pump()
assert canvas.mapTool() is pan
s = dock.sampling()
assert s.region == (-5, -5, 195, 95) and s.region_crs == "EPSG:3857", s
assert not dock.fraction_spin.isEnabled()  # the share is not used with a drawn region
assert not dock.region._band.asGeometry().isEmpty()  # dashed on the map
run_and_wait()
assert preview_count() == 200, preview_count()

# the current map view
canvas.setExtent(QgsRectangle(495, 495, 605, 605))
canvas.refresh()
pump()
dock.region_from_map_view()
ext = canvas.extent()
inside = sum(1 for f in layer.getFeatures() if ext.contains(f.geometry().asPoint()))
run_and_wait()
assert preview_count() == inside, (preview_count(), inside)

# other sampling modes: no region, no outline, no button
dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(SamplingMode.RANDOM.value))
pump()
assert dock.sampling().region is None and not dock._region_action.isVisible()
assert dock.region._band.asGeometry().isEmpty()
dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(SamplingMode.REGION.value))
pump()
assert dock.sampling().region is not None and not dock.region._band.asGeometry().isEmpty()

# saved in the project; reading it back does not mark the project changed
project = QgsProject.instance()
dock.write_to_project()
saved = dock.region.rect
dock.region.clear()
assert dock.sampling().region is None and dock.fraction_spin.isEnabled()
project.setDirty(False)
dock.read_from_project()
assert dock.region.rect == saved and not project.isDirty()
dock.region.clear()
dock.write_to_project()
assert project.readEntry(PROJECT_SCOPE, "preview_region", "")[0] == ""

dock.shutdown()
QgsProject.instance().clear()
pump()
app.exitQgis()
print("OK")
