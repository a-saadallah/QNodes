"""Python nodes in QGIS: the template file, ctx.run (Processing), main-thread nodes, CRS values,
reloading when a file is saved, and errors in the log. Runs inside QGIS (CI: the QGIS Docker images).
The node folders are redirected to a temporary folder (the real profile is never touched)."""

import importlib.util
import os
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
from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsVectorLayer

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()

from qgis.PyQt.QtCore import QPointF

from qnodes.core.engine import RunMode
from qnodes.core.sampling import SamplingMode
from qnodes.qgis_nodes import build_registry, group_library, python_nodes

TMP = Path(tempfile.mkdtemp(prefix="qnodes_py_"))
MINE, TEAM = TMP / "mine", TMP / "team"
python_nodes.user_nodes_dir = lambda: MINE
group_library.team_library_dir = lambda: str(TEAM)

(TEAM / "nodes").mkdir(parents=True)
(TEAM / "nodes" / "team_nodes.py").write_text(
    """from qgis.core import QgsProject
from qnodes.sdk import CRS, INTEGER, STRING, VECTOR, Input, Output, node


@node("team.layer_count", "Project layers", category="Team", main_thread=True, outputs=[Output("n", INTEGER)])
def layer_count(ctx):
    return len(QgsProject.instance().mapLayers())  # the project: only on the main thread


@node(
    "team.describe",
    inputs=[
        Input("layer", VECTOR),
        Input("crs", CRS, default="EPSG:4326"),
        Input("f", STRING, field_of="layer"),
    ],
    outputs=[Output("text", STRING)],
)
def describe(ctx, layer, crs, f):
    return f"{layer.featureCount()} {crs.authid()} {f} {'preview' if ctx.is_preview else 'full'}"
""",
    encoding="utf-8",
)

from qnodes.ui import dock as dock_module
from qnodes.ui.dock import QNodesDock

revealed = []
dock_module.reveal_file = revealed.append  # no file manager windows in tests


def pump(n=10):
    for _ in range(n):
        app.processEvents()


# 6 squares with areas 4, 16, 36, ... (side 2, 4, 6, ...), 30 m apart
layer = QgsVectorLayer("Polygon?crs=EPSG:3857&field=side:integer", "Squares", "memory")
feats = []
for i in range(6):
    f = QgsFeature(layer.fields())
    side = 2 * (i + 1)
    x = i * 30
    f.setGeometry(
        QgsGeometry.fromRect(QgsGeometry.fromPointXY(QgsPointXY(x, 0)).boundingBox().buffered(side / 2))
    )
    f.setAttributes([side])
    feats.append(f)
layer.dataProvider().addFeatures(feats)
QgsProject.instance().addMapLayer(layer)

reg = build_registry()
assert "team.layer_count" in reg and "team.describe" in reg, sorted(reg.python_nodes)
assert reg.get("team.describe").input("crs").meta["widget"] == "crs"

dock = QNodesDock(None, reg)
dock.confirm_trust = lambda tab, found: True
dock.show()
dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(SamplingMode.NONE.value))
pump()

# the template: a new file in your folder, loaded at once
path = dock.new_python_nodes()
assert path.parent == MINE and path.name == "my_nodes.py" and revealed == [str(path)], path
assert "my.keep_largest" in reg and "my.buffer_dissolve" in reg, sorted(reg.python_nodes)
assert "team.describe" in reg  # the team folder is still loaded
s = dock.scene
g = s.graph


def add(type_id, x, y, **values):
    return s.add_node(type_id, QPointF(x, y), values or None).node.id


src = add("qnodes.vector_input", 0, 0, layer=layer.id())
big = add("my.keep_largest", 300, 0, count=2)
bd = add("my.buffer_dissolve", 300, 300, distance=20.0)
count = add("team.layer_count", 300, 600)
desc = add("team.describe", 600, 600, crs="EPSG:2056", f="side")
v1 = add("qnodes.viewer", 600, 0)
v2 = add("qnodes.viewer", 600, 300)
for a, b, c, d in [
    (src, "layer", big, "layer"),
    (big, "layer", v1, "layer"),
    (src, "layer", bd, "layer"),
    (bd, "layer", v2, "layer"),
    (src, "layer", desc, "layer"),
]:
    g.connect(a, b, c, d)
s._rebuild()


def run_and_wait():
    dock.run(RunMode.FULL)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 120:
        pump()
        time.sleep(0.05)
    pump(20)


def result(viewer):
    return QgsProject.instance().mapLayer(dock.viewer_layers[(dock.active.id, viewer)])


run_and_wait()
errors = {n: i.error for n, i in s.node_items.items() if i.status == "error"}
assert not errors, errors
assert sorted(f["side"] for f in result(v1).getFeatures()) == [10, 12], "keep largest"
assert result(v2).featureCount() == 1, "buffer + dissolve: one feature"


def run_node(nid):
    s.request_run_node(nid)  # like clicking the node's run badge: a preview run of that node
    t0 = time.time()
    while (dock.task is not None or s.node_items[nid].status in (None, "running")) and time.time() - t0 < 60:
        pump()
        time.sleep(0.05)
    pump(10)
    item = s.node_items[nid]
    assert item.status in ("ok", "cached"), (item.status, item.error)


def outputs_of(nid):
    for outs, _ in dock.engine.cache.entries():
        if outs is not None and set(outs) == {o.name for o in reg.get(g.nodes[nid].type_id).outputs}:
            yield outs


run_node(count)
assert any(o["n"] == len(QgsProject.instance().mapLayers()) for o in outputs_of(count)), list(
    outputs_of(count)
)
run_node(desc)
# sampling is off, so the preview uses the full data
assert any(o["text"] == "6 EPSG:2056 side full" for o in outputs_of(desc)), list(outputs_of(desc))

# saving the file reloads it: a changed label shows on the canvas at once
text = path.read_text(encoding="utf-8").replace('"Keep largest"', '"Keep the largest"')
path.write_text(text, encoding="utf-8")
t0 = time.time()
while reg.get("my.keep_largest").label != "Keep the largest" and time.time() - t0 < 10:
    pump()
    time.sleep(0.05)
assert reg.get("my.keep_largest").label == "Keep the largest"
pump(5)
assert s.node_items[big].node_type.label == "Keep the largest"
assert "Python nodes loaded" in dock.status.text(), dock.status.text()

# a broken file: reported in the log with its line, the others keep working
(MINE / "broken.py").write_text(
    "from qnodes.sdk import node\n\n@node('x.y')\ndef f(ctx):\n    return undefined_name\nboom(\n",
    encoding="utf-8",
)
errors = dock.reload_python_nodes()
assert errors and "broken.py, line 6: SyntaxError" in errors[0], errors
assert "broken.py" in dock.log_view.toPlainText()
assert "my.keep_largest" in reg
(MINE / "broken.py").unlink()
assert dock.reload_python_nodes() == []

# a node whose file is gone shows as missing; the graph keeps it
path.unlink()
dock.reload_python_nodes()
assert "my.keep_largest" not in reg and big in g.nodes and s.node_items[big].node_type is None

dock.shutdown()
QgsProject.instance().clear()
pump()
app.exitQgis()
print("OK")
