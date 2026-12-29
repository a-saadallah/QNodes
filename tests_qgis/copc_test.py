"""COPC point clouds in the editor, without QGIS's PDAL provider (as in the QGIS Docker images):
Region previews made by the pdal program, re-run and closed right away, never indexed by QGIS.

Removing a preview layer while QGIS indexed it in the background crashed QGIS; COPC files must
open with the "copc" provider (the "pdal" provider indexes them again).

Needs the pdal program with writers.copc (PDAL 2.4+); without it the test is skipped."""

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
from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsPointCloudLayer,
    QgsProject,
    QgsProviderRegistry,
    QgsRectangle,
)

app = QgsApplication([], True)
app.initQgis()

from qnodes.core.manifest import ManifestError
from qnodes.qgis_nodes import pdal_nodes, runtime


def skip(why):
    print(f"SKIPPED: {why}")
    app.exitQgis()
    sys.exit(0)


try:
    PDAL = pdal_nodes.find_pdal({})
except ManifestError as exc:
    skip(exc)
if not pdal_nodes.has_stage(PDAL, "writers.copc"):
    skip("this pdal cannot write COPC (PDAL 2.4+)")
if "copc" not in QgsProviderRegistry.instance().providerList():
    skip("this QGIS has no COPC provider")
print("pdal:", PDAL)

sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()

from qgis.PyQt.QtCore import QPointF

from qnodes.core.engine import RunMode
from qnodes.core.sampling import SamplingMode
from qnodes.qgis_nodes import build_registry, io_nodes
from qnodes.ui import dock as dock_module
from qnodes.ui.dock import QNodesDock

dock_module.tool_config = lambda: {}  # no PDAL setting: the pdal found above is used
TMP = Path(tempfile.mkdtemp(prefix="qnodes_copc_"))


def pump(seconds=0.3):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


# 40 x 40 m of points (0.5 m spacing), written as COPC by the pdal program
X0, Y0, N = 2600000.0, 1200000.0, 80 * 80
rows = ["X,Y,Z,Classification"] + [
    f"{X0 + i * 0.5},{Y0 + j * 0.5},{400 + 0.1 * i:.2f},2" for i in range(80) for j in range(80)
]
(TMP / "points.csv").write_text("\n".join(rows))
cloud_path = TMP / "points.copc.laz"
(TMP / "make.json").write_text(
    json.dumps(
        [
            {"type": "readers.text", "filename": str(TMP / "points.csv")},
            {"type": "writers.copc", "filename": str(cloud_path), "a_srs": "EPSG:2056"},
        ]
    )
)
subprocess.run([PDAL, "pipeline", str(TMP / "make.json")], check=True)

# a COPC file opens with "copc", never "pdal" (which would index it again: <name>.copc.copc.laz)
opened = runtime.pointcloud_on_main(str(cloud_path), "points", "pdal")
assert opened.providerType() == "copc" and opened.isValid(), opened.providerType()
assert opened.pointCount() == N, opened.pointCount()
assert not io_nodes.needs_indexing(opened)
opened = None
print("COPC opens with the copc provider")

cloud = QgsPointCloudLayer(str(cloud_path), "Cloud", "copc")
assert cloud.isValid(), cloud.error().summary()
QgsProject.instance().addMapLayer(cloud)
QgsProject.instance().setCrs(QgsCoordinateReferenceSystem("EPSG:2056"))

dock = QNodesDock(None, build_registry())
dock.confirm_trust = lambda tab, found: True
dock.show()
dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(SamplingMode.REGION.value))
pump()


def run_and_wait(tab):
    tab.scene._rebuild()
    dock.run(RunMode.PREVIEW, tab=tab)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 120:
        pump(0.05)
    pump(0.2)


def errors(tab):
    return {i.node.type_id: i.error for i in tab.scene.node_items.values() if i.status == "error"}


def copies_of_copies():
    return [str(p) for p in Path(dock.engine.temp_dir).rglob("*.copc.copc.laz")]


# Region previews: Point cloud input -> Viewer, and a PDAL pipeline -> Point cloud -> Viewer.
# Each graph is run, run again on another region right away, and closed right away.
for _round in range(3):
    tab = dock.new_graph()
    g = tab.scene.graph
    for nid in list(g.nodes):
        g.remove_node(nid)
    src = tab.scene.add_node("qnodes.pointcloud_input", QPointF(0, 0), {"layer": cloud.id()}).node.id
    view = tab.scene.add_node("qnodes.viewer", QPointF(300, 0), None).node.id
    thin = tab.scene.add_node("pdal.thin", QPointF(300, 300), None).node.id
    to_pc = tab.scene.add_node("pdal.to_pointcloud", QPointF(600, 300), None).node.id
    view2 = tab.scene.add_node("qnodes.viewer", QPointF(900, 300), None).node.id
    g.connect(src, "layer", view, "layer")
    g.connect(src, "layer", thin, "pipeline")
    g.connect(thin, "pipeline", to_pc, "pipeline")
    g.connect(to_pc, "pointcloud", view2, "layer")
    for half in (0, 1):
        x = X0 + half * 20
        dock.region.set(QgsRectangle(x, Y0, x + 20, Y0 + 20), QgsCoordinateReferenceSystem("EPSG:2056"))
        run_and_wait(tab)
        assert not errors(tab), errors(tab)
        for v in (view, view2):
            shown = QgsProject.instance().mapLayer(dock.viewer_layers[(tab.id, v)])
            assert shown.providerType() == "copc", (v, shown.providerType(), shown.source())
            assert 0 < shown.pointCount() < N, shown.pointCount()
    dock.delete_graph(dock.tabs.index(tab), confirm=False)
    pump(0.05)
pump(5)  # QGIS crashed in this time when it still indexed a removed preview
assert not copies_of_copies(), copies_of_copies()
print("region previews: COPC, re-run and closed right away, never indexed")

dock.shutdown()
dock = None
QgsProject.instance().clear()
pump()
app.exitQgis()
print("OK")
