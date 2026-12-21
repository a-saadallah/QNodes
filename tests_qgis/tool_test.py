"""Node groups from the group library as Processing tools (Processing Toolbox › QNodes).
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
    QgsPointXY,
    QgsProcessingAlgRunnerTask,
    QgsProcessingContext,
    QgsProcessingFeedback,
    QgsProcessingParameterNumber,
    QgsProcessingParameterVectorDestination,
    QgsProcessingParameterVectorLayer,
    QgsProject,
    QgsVectorLayer,
)

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()
import processing

from qnodes.core import Graph, grouplib, nodegroups
from qnodes.qgis_nodes import build_registry
from qnodes.qgis_nodes.processing_provider import PROVIDER_ID, QNodesProvider, tool_name

reg = build_registry()
lib_dir = tempfile.mkdtemp(prefix="qnodes_tool_lib_")
out_dir = tempfile.mkdtemp(prefix="qnodes_tool_out_")
grouplib.set_library(grouplib.Library([("My library", lib_dir)]))  # never the user's own library

# points in a project layer
pts = QgsVectorLayer("Point?crs=EPSG:3857&field=id:integer", "pts", "memory")
feats = []
for i in range(5):
    f = QgsFeature(pts.fields())
    f.setAttributes([i])
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i * 100.0, 0.0)))
    feats.append(f)
pts.dataProvider().addFeatures(feats)
QgsProject.instance().addMapLayer(pts)

# a group: points -> buffer (distance from a group input) -> buffered, plus the count
g = Graph(reg)
g.add_node("qnodes.vector_input", id="in", values={"layer": pts.id()})
g.add_node("native:buffer", id="buf", values={"DISTANCE": 5.0, "SEGMENTS": 8})
g.add_node("qnodes.viewer", id="view")
g.connect("in", "layer", "buf", "INPUT")
g.connect("buf", "OUTPUT", "view", "layer")
group_node = nodegroups.make_group(g, ["buf"], name="Buffer points")
group = g.groups[nodegroups.group_id_of(group_node.type_id)]
inner = group.graph
gin = next(n for n in inner.nodes.values() if n.type_id == nodegroups.GROUP_INPUT)
inner.connect(gin.id, nodegroups.NEW_SOCKET, "buf", "DISTANCE")  # distance becomes a parameter
IN, DIST = [s.name for s in group.inputs]
(OUT,) = [s.name for s in group.outputs]
assert group.inputs[1].type.value == "number", group.inputs[1]
grouplib.current().save(g, group.id, lib_dir)

provider = QNodesProvider(lambda: reg)
assert QgsApplication.processingRegistry().addProvider(provider)
grouplib.add_listener(provider.refreshAlgorithms)
alg_id = f"{PROVIDER_ID}:buffer_points"
alg = QgsApplication.processingRegistry().algorithmById(alg_id)
assert alg is not None, [a.id() for a in provider.algorithms()]
assert alg.displayName() == "Buffer points" and alg.group() == "My library"
params = {p.name(): p for p in alg.parameterDefinitions()}
assert isinstance(params[IN], QgsProcessingParameterVectorLayer), params
assert isinstance(params[DIST], QgsProcessingParameterNumber)
assert params[DIST].defaultValue() == 5.0, params[DIST].defaultValue()
assert isinstance(params[OUT], QgsProcessingParameterVectorDestination), params

# processing.run: everything on the main thread
target = os.path.join(out_dir, "buffered.gpkg")
result = processing.run(alg_id, {IN: pts, DIST: 20.0, OUT: target})
assert result[OUT] == target and os.path.exists(target), result
out = QgsVectorLayer(target, "out", "ogr")
assert out.isValid() and out.featureCount() == 5, out.featureCount()
area = next(out.getFeatures()).geometry().area()
assert 1200 < area < 1300, area  # pi * 20^2, from the parameter (not the group's 5)

# temporary output and the default distance
result = processing.run(alg_id, {IN: pts, OUT: "TEMPORARY_OUTPUT"})
tmp = QgsVectorLayer(result[OUT], "tmp", "ogr")
assert tmp.isValid() and tmp.featureCount() == 5
assert 70 < next(tmp.getFeatures()).geometry().area() < 80  # pi * 5^2

# in a background task, as the toolbox runs it (process in a worker thread)
context = QgsProcessingContext()
context.setProject(QgsProject.instance())
feedback = QgsProcessingFeedback()
done = {}
task_alg = alg.create()
task = QgsProcessingAlgRunnerTask(
    task_alg, {IN: pts.id(), DIST: 10.0, OUT: os.path.join(out_dir, "task.gpkg")}, context, feedback
)
task.executed.connect(lambda ok, res: done.update(ok=ok, res=res))
QgsApplication.taskManager().addTask(task)
for _ in range(600):
    app.processEvents()
    if done:
        break
    time.sleep(0.05)
assert done.get("ok"), done
task_out = QgsVectorLayer(done["res"][OUT], "task", "ogr")
assert task_out.isValid() and task_out.featureCount() == 5

# saving to the library refreshes the toolbox
group.name = "Buffer points renamed"
grouplib.current().save(g, group.id, lib_dir)
ids = [a.id() for a in provider.algorithms()]
assert ids == [f"{PROVIDER_ID}:buffer_points_renamed"], ids

# two groups with the same name get different tool names
taken = set()
e = grouplib.current().entries()[0]
assert tool_name(e, taken) == "buffer_points_renamed"
taken.add("buffer_points_renamed")
assert tool_name(e, taken) == f"buffer_points_renamed_{e.id[:6]}"

# our tools never become QNodes nodes themselves
reg2 = build_registry()
assert not [t.id for t in reg2 if t.id.startswith(PROVIDER_ID + ":")]
grouplib.set_library(grouplib.Library([("My library", lib_dir)]))  # build_registry chose the real folders

# parameter and output types
from qgis.core import (  # noqa: E402
    QgsProcessingException,
    QgsProcessingOutputBoolean,
    QgsProcessingOutputNumber,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterEnum,
    QgsProcessingParameterRasterDestination,
    QgsProcessingParameterString,
)

from qnodes.core.sockets import SocketDef  # noqa: E402
from qnodes.core.sockets import SocketType as T  # noqa: E402
from qnodes.qgis_nodes.processing_provider import output_for, parameter_for  # noqa: E402

enum = parameter_for(SocketDef("mode", T.STRING, default="b", meta={"choices": ["a", "b"]}))
assert (
    isinstance(enum, QgsProcessingParameterEnum) and enum.options() == ["a", "b"] and enum.defaultValue() == 1
)
assert isinstance(parameter_for(SocketDef("flag", T.BOOL, default=True)), QgsProcessingParameterBoolean)
assert isinstance(parameter_for(SocketDef("text", T.STRING, default="x")), QgsProcessingParameterString)
whole = parameter_for(SocketDef("n", T.INTEGER, default=3, optional=True, meta={"min": 1}))
assert whole.dataType() == QgsProcessingParameterNumber.Type.Integer and whole.minimum() == 1
assert whole.flags() & whole.FlagOptional if hasattr(whole, "FlagOptional") else True
assert isinstance(output_for(SocketDef("r", T.RASTER), "r")[1], QgsProcessingParameterRasterDestination)
assert isinstance(output_for(SocketDef("c", T.INTEGER), "c")[1], QgsProcessingOutputNumber)
assert isinstance(output_for(SocketDef("b", T.BOOL), "b")[1], QgsProcessingOutputBoolean)

# a group that needs a node type that is not installed: a clear error, nothing written
raw = grouplib.file_data(g, group.id)
raw["id"] = "missing00000"
raw["name"] = "Needs missing"
for n in raw["group"]["nodes"]:
    if n["type"] == "native:buffer":
        n["type"] = "nopack:missing_tool"
import json  # noqa: E402

with open(os.path.join(lib_dir, "needs_missing.qngroup"), "w", encoding="utf-8") as f:
    json.dump(raw, f)
grouplib.changed()
broken = QgsApplication.processingRegistry().algorithmById(f"{PROVIDER_ID}:needs_missing")
assert broken is not None, [a.id() for a in provider.algorithms()]


class Errors(QgsProcessingFeedback):
    def __init__(self):
        super().__init__()
        self.errors = []

    def reportError(self, error, fatalError=False):  # noqa: N802, N803
        self.errors.append(error)


errors = Errors()
try:
    processing.run(broken, {IN: pts, OUT: os.path.join(out_dir, "never.gpkg")}, feedback=errors)
    raise AssertionError("ran a group with a missing node type")
except QgsProcessingException:
    assert any("nopack:missing_tool" in e for e in errors.errors), errors.errors
assert not os.path.exists(os.path.join(out_dir, "never.gpkg"))

# --- a whole graph: the dock's "Export as Processing tool" ---
from qnodes.qgis_nodes import group_library  # noqa: E402
from qnodes.ui.dock import QNodesDock  # noqa: E402

real_folders = group_library.folders
group_library.folders = lambda: [("My library", lib_dir)]  # never the user's own library
try:
    dock = QNodesDock(None, reg)
    whole = Graph(reg)
    whole.add_node("qnodes.vector_input", id="src", values={"layer": pts.id()})
    whole.add_node("native:buffer", id="buf", values={"DISTANCE": 5.0, "SEGMENTS": 8})
    whole.add_node("native:centroids", id="cen")
    whole.add_node("qnodes.viewer", id="v1", label="Buffers")
    whole.add_node("qnodes.viewer", id="v2", label="Centres")
    whole.connect("src", "layer", "buf", "INPUT")
    whole.connect("buf", "OUTPUT", "v1", "layer")
    whole.connect("buf", "OUTPUT", "cen", "INPUT")
    whole.connect("cen", "OUTPUT", "v2", "layer")
    dock.load_graph(whole.to_dict())
    before = dock.scene.root.to_dict()
    seen = {}

    def ask(dialog):
        seen["names"] = [it.text(2) for it in dialog.layer_items + dialog.result_items]
        dialog.name_edit.setText("Buffer and centres")
        dialog.check("buf", "DISTANCE", "Distance")
        return True

    assert not dock.tool_btn.icon().isNull()
    tool_id = dock.export_tool(dock.graph_bar.current(), ask=ask)
    assert seen["names"] == ["pts", "Buffers", "Centres"], seen
    assert tool_id == f"{PROVIDER_ID}:buffer_and_centres", tool_id
    assert dock.scene.root.meta["tool"]["params"] == [["buf", "DISTANCE", "Distance"]]
    before["meta"] = dock.scene.root.to_dict()["meta"]
    assert dock.scene.root.to_dict() == before  # only the export settings were remembered
    tool = QgsApplication.processingRegistry().algorithmById(tool_id)
    assert [p.name() for p in tool.parameterDefinitions()] == ["pts", "distance", "buffers", "centres"], [
        p.name() for p in tool.parameterDefinitions()
    ]
    res = processing.run(
        tool_id, {"pts": pts, "distance": 25.0, "buffers": "TEMPORARY_OUTPUT", "centres": "TEMPORARY_OUTPUT"}
    )
    buffers = QgsVectorLayer(res["buffers"], "b", "ogr")
    centres = QgsVectorLayer(res["centres"], "c", "ogr")
    assert buffers.featureCount() == 5 and 1900 < next(buffers.getFeatures()).geometry().area() < 2000
    assert centres.featureCount() == 5 and centres.geometryType() == 0  # points
    # again: the dialog remembers the choices; the file of the same name is replaced after asking
    asked = []
    again = dock.export_tool(
        dock.graph_bar.current(),
        ask=lambda d: (seen.update(again=d.values()), True)[1],
        confirm=lambda text: asked.append(text) or True,
    )
    assert (
        seen["again"]["params"] == [["buf", "DISTANCE", "Distance"]]
        and seen["again"]["name"] == "Buffer and centres"
    )
    assert asked and again == tool_id, (asked, again)
    assert len([e for e in grouplib.current().entries() if e.name == "Buffer and centres"]) == 1
    # no result: nothing exported
    from qgis.PyQt.QtWidgets import QMessageBox  # noqa: E402

    infos = []
    real_info = QMessageBox.information
    QMessageBox.information = lambda *a, **k: infos.append(a[2])
    try:
        dock.load_graph(Graph(reg).to_dict())
        assert dock.export_tool(dock.graph_bar.current(), ask=lambda d: True) is None and infos
    finally:
        QMessageBox.information = real_info
    dock.shutdown()
finally:
    group_library.folders = real_folders
print("export graph as tool ok")

grouplib.remove_listener(provider.refreshAlgorithms)
QgsApplication.processingRegistry().removeProvider(provider)

# the plugin adds the provider when QGIS starts and removes it on unload
from qgis.core import QgsMapLayer  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow  # noqa: E402

import qnodes  # noqa: E402


class FakeIface:
    def __init__(self):
        self.window = QMainWindow()

    def mainWindow(self):  # noqa: N802
        return self.window

    def __getattr__(self, name):  # addPluginToMenu, addToolBarIcon, ...
        return lambda *args, **kwargs: None


plugin = qnodes.classFactory(FakeIface())
plugin.initGui()
grouplib.set_library(grouplib.Library([("My library", lib_dir)]))  # initGui chose the real folders
assert QgsApplication.processingRegistry().providerById(PROVIDER_ID) is plugin.provider
assert QgsApplication.processingRegistry().algorithmById(f"{PROVIDER_ID}:buffer_points_renamed") is not None
assert plugin.registry is None  # node types only built when first needed
result = processing.run(f"{PROVIDER_ID}:buffer_points_renamed", {IN: pts, OUT: "TEMPORARY_OUTPUT"})
assert QgsVectorLayer(result[OUT], "x", "ogr").featureCount() == 5 and plugin.registry is not None
plugin.unload()
assert QgsApplication.processingRegistry().providerById(PROVIDER_ID) is None
grouplib.changed()  # no listener left behind
print("tool test ok")

# Shut QGIS down before Python does: layers deleted after QgsApplication crash the interpreter.
import gc  # noqa: E402

plugin = provider = result = None
for _name in [n for n, v in globals().items() if isinstance(v, QgsMapLayer)]:
    globals().pop(_name)
QgsProject.instance().clear()
gc.collect()
for _ in range(5):
    QgsApplication.processEvents()
QgsApplication.exitQgis()
