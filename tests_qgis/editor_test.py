"""Editor test with real mouse events, run inside the QGIS Docker images in CI.

Builds a graph by dragging between sockets, edits fields, uses undo/redo,
viewer, detach, duplicate/delete/collapse, runs a preview twice (second run
must come from the cache) and shuts down cleanly.
Set QNODES_SCREENSHOT=path.png to save a screenshot.
"""

import importlib.util
import json
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The repository root is the plugin; import it as package "qnodes".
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
from qgis.PyQt.QtCore import QEvent, QPointF, Qt
from qgis.PyQt.QtGui import QMouseEvent
from qgis.PyQt.QtWidgets import QApplication

from qnodes.core.engine import RunMode
from qnodes.qgis_nodes import build_registry
from qnodes.ui.dock import QNodesDock


def pump(n=10):
    for _ in range(n):
        app.processEvents()


reg = build_registry()
dock = QNodesDock(None, reg)
dock.resize(1500, 820)
dock.show()
pump()
scene, view = dock.scene, dock.view

pts = QgsVectorLayer("Point?crs=EPSG:3857", "Trees", "memory")
fs = []
for i in range(2000):
    f = QgsFeature()
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY((i % 50) * 10, (i // 50) * 10)))
    fs.append(f)
pts.dataProvider().addFeatures(fs)
QgsProject.instance().addMapLayer(pts)

# --- build through the scene API (as menu/search would) ---
inp = scene.add_node("qnodes.vector_input", QPointF(0, 0), {"layer": pts.id()})
buf = scene.add_node("native:buffer", QPointF(300, -40))
dis = scene.add_node("native:dissolve", QPointF(620, 0))
num = scene.add_node("qnodes.number", QPointF(0, 170), {"value": 4.0})
pump()


def send(kind, sp, buttons, mods=Qt.KeyboardModifier.NoModifier):
    vp = view.viewport()
    p = QPointF(view.mapFromScene(sp))
    gp = QPointF(vp.mapToGlobal(p.toPoint()))
    btn = Qt.MouseButton.LeftButton if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton
    ev = QMouseEvent(kind, p, gp, btn, buttons, mods)
    QApplication.sendEvent(vp, ev)
    pump(2)


def drag(a, b, mods=Qt.KeyboardModifier.NoModifier):
    L = Qt.MouseButton.LeftButton
    send(QEvent.Type.MouseButtonPress, a, L, mods)
    for t in (0.3, 0.6, 1.0):
        send(QEvent.Type.MouseMove, a + (b - a) * t, L, mods)
    send(QEvent.Type.MouseButtonRelease, b, Qt.MouseButton.NoButton, mods)


view.frame()
pump()
# --- connect with real mouse drags ---
drag(inp.socket(True, "layer").scenePos(), buf.socket(False, "INPUT").scenePos())
drag(buf.socket(True, "OUTPUT").scenePos(), dis.socket(False, "INPUT").scenePos())
drag(num.socket(True, "value").scenePos(), buf.socket(False, "DISTANCE").scenePos())
print("links after drags:", len(scene.graph.links))
assert len(scene.graph.links) == 3, scene.graph.links
# incompatible: number -> vector input should be refused
drag(num.socket(True, "value").scenePos(), dis.socket(False, "INPUT").scenePos())
assert len(scene.graph.links) == 3

# --- drag a number field: SEGMENTS on buffer ---
row = next(r for r in buf.rows if r.sdef and r.sdef.name == "SEGMENTS")
f = buf.field_rect(row)
start = buf.mapToScene(f.center())
before = buf.node.values.get("SEGMENTS")
drag(start, start + QPointF(80, 0))
print("SEGMENTS", before, "->", buf.node.values.get("SEGMENTS"))
assert buf.node.values.get("SEGMENTS") != before

# --- bool field click ---
row = next(r for r in buf.rows if r.sdef and r.sdef.name == "DISSOLVE")
p = buf.mapToScene(buf.field_rect(row).center())
send(QEvent.Type.MouseButtonPress, p, Qt.MouseButton.LeftButton)
send(QEvent.Type.MouseButtonRelease, p, Qt.MouseButton.NoButton)
print("DISSOLVE:", buf.node.values.get("DISSOLVE"))

# --- undo / redo ---
n_undo = scene.undo_stack.count()
scene.undo_stack.undo()
pump()
print("undo restores DISSOLVE:", scene.graph.nodes[buf.node.id].values.get("DISSOLVE"))
scene.undo_stack.redo()
pump()
assert len(scene.graph.links) == 3

# --- viewer via ctrl+shift+click on dissolve header ---
dis = scene.node_items[dis.node.id]
hp = dis.mapToScene(QPointF(60, 12))
mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
send(QEvent.Type.MouseButtonPress, hp, Qt.MouseButton.LeftButton, mods)
send(QEvent.Type.MouseButtonRelease, hp, Qt.MouseButton.NoButton, mods)
viewers = [n for n in scene.graph.nodes.values() if n.type_id == "qnodes.viewer"]
print("viewer nodes:", len(viewers), "links:", len(scene.graph.links))
assert len(viewers) == 1 and len(scene.graph.links) == 4

# --- detach by dragging from a connected input onto empty space far away (no search in test) ---
scene.search_opener = None
b_in = scene.node_items[buf.node.id].socket(False, "DISTANCE").scenePos()
drag(b_in, b_in + QPointF(-60, 260))
print("links after detach:", len(scene.graph.links))
assert len(scene.graph.links) == 3
scene.undo_stack.undo()
pump()
assert len(scene.graph.links) == 4

# --- copy/paste, duplicate, delete, mute, collapse ---
scene.clearSelection()
scene.node_items[dis.node.id].setSelected(True)
scene.duplicate_selected()
pump()
assert len(scene.graph.nodes) == 6
scene.delete_selected()
pump()
assert len(scene.graph.nodes) == 5
scene.clearSelection()
scene.node_items[num.node.id].setSelected(True)
scene.toggle_collapsed()
pump()
assert scene.graph.nodes[num.node.id].ui.get("collapsed")
scene.toggle_collapsed()
pump()

# --- run preview, check status badges ---
dock.mode_combo.setCurrentIndex(1)  # random %
dock.run(RunMode.PREVIEW)
run_task = dock.task
seen = {"started": [], "done": [], "progress": []}
run_task.nodeStarted.connect(lambda nid, i, n: seen["started"].append((i, n)))
run_task.nodeDone.connect(lambda nid, r: seen["done"].append(r.status.value))
run_task.progressChanged.connect(lambda p: seen["progress"].append(p))
assert dock.progress.isVisible() and dock.elapsed.isVisible()
t0 = time.time()
while dock.task is not None and time.time() - t0 < 60:
    pump()
    time.sleep(0.05)
pump(20)
print("status:", dock.status.text())
first = {scene.node_items[n].title: scene.node_items[n].status for n in scene.node_items}
print("first run:", first)
assert set(first.values()) == {"ok"}, first
print("progress:", seen["started"], seen["done"], f"{len(seen['progress'])} updates")
assert [i for i, _ in seen["started"]] == list(range(5)) and {n for _, n in seen["started"]} == {5}
assert seen["done"] == ["ok"] * 5
assert seen["progress"] == sorted(seen["progress"]), "progress only moves forward"
assert seen["progress"][-1] == 100
assert not dock.progress.isVisible() and not dock.elapsed.isVisible()
scene.clearSelection()
scene.node_items[buf.node.id].setSelected(True)
view.frame()
pump()
if os.environ.get("QNODES_SCREENSHOT"):
    dock.grab().save(os.environ["QNODES_SCREENSHOT"])


def run_and_wait(mode=RunMode.PREVIEW):
    dock.run(mode)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 60:
        pump()
        time.sleep(0.05)
    pump(20)


# second preview run: nothing changed, so nothing runs; the viewer's layer stays on the map
shown = dict(dock.viewer_layers)
run_and_wait()
second = {scene.node_items[n].title: scene.node_items[n].status for n in scene.node_items}
print("second run:", second, "|", dock.status.text())
assert set(second.values()) == {"cached"}, second
assert dock.viewer_layers == shown and QgsProject.instance().mapLayer(next(iter(shown.values())))

# a node that feeds no output never runs, and adding it re-runs nothing
spare = scene.add_node("native:centroids", QPointF(0, 600))
run_and_wait()
third = {nid: scene.node_items[nid].status for nid in scene.node_items}
print("third run:", dock.status.text())
assert third.pop(spare.node.id) is None and set(third.values()) == {"cached"}, third

# a new graph starts with a Viewer and an Export; with nothing connected nothing runs
fresh = dock.default_graph()
assert sorted(n.type_id for n in fresh.nodes.values()) == ["qnodes.export", "qnodes.viewer"]
assert fresh.output_nodes() == []

# --- several graphs: new, rename, duplicate, switch, save/load with the project, delete ---
project = QgsProject.instance()
first_tab = dock.active
n_first = len(first_tab.scene.graph.nodes)
assert [t.name for t in dock.tabs] == ["Graph 1"]
t2 = dock.new_graph()
pump()
assert dock.active is t2 and dock.view.scene() is t2.scene and t2.name == "Graph 2"
assert sorted(n.type_id for n in dock.graph.nodes.values()) == ["qnodes.export", "qnodes.viewer"]
dock.rename_graph(1, "Roads")
dock.rename_graph(0, "roads")  # names are unique, case-insensitive
assert [t.name for t in dock.tabs] == ["roads 2", "Roads"], [t.name for t in dock.tabs]
top = project.layerTreeRoot().findGroup("QNodes Preview")
assert [c.name() for c in top.children()] == ["roads 2"], "preview group follows the graph's name"
dup = dock.duplicate_graph(0)
assert dup.name == "roads 2 copy" and len(dup.scene.graph.nodes) == n_first and dock.active is dup
dock.activate(0)
pump()
assert dock.scene is first_tab.scene and dock.view.scene() is first_tab.scene
if os.environ.get("QNODES_SCREENSHOT"):
    dock.grab().save(os.environ["QNODES_SCREENSHOT"].replace(".png", "_tabs.png"))
dock.write_to_project()
dock.read_from_project()
pump()
assert [t.name for t in dock.tabs] == ["roads 2", "Roads", "roads 2 copy"], [t.name for t in dock.tabs]
assert dock.active is dock.tabs[0] and len(dock.graph.nodes) == n_first
assert [dock.graph_bar.tabs.tabText(i) for i in range(3)] == ["roads 2", "Roads", "roads 2 copy"]
dock.delete_graph(2, confirm=False)
dock.delete_graph(0, confirm=False)
assert [t.name for t in dock.tabs] == ["Roads"] and dock.active.name == "Roads"
dock.delete_graph(0, confirm=False)  # the last graph: a fresh default one replaces it
assert len(dock.tabs) == 1 and dock.graph_bar.count() == 1 and len(dock.graph.nodes) == 2
# projects of older versions stored one graph under "graph"
legacy = dock.graph.to_dict()
project.removeEntry("qnodes", "graphs")
project.writeEntry("qnodes", "graph", json.dumps(legacy))
dock.read_from_project()
assert len(dock.tabs) == 1 and len(dock.graph.nodes) == 2
print("graphs ok: new, rename, duplicate, switch, project save/load, delete, old projects")
# --- the help file: present, and its colour legend matches what the editor draws ---
import re

from qnodes.ui import help as qhelp
from qnodes.ui import theme

assert os.path.exists(qhelp.HELP_FILE) and qhelp.help_url("sockets").fragment() == "sockets"
assert qhelp.help_file("de").endswith("index.de.html") and qhelp.help_file("de_AT").endswith("index.de.html")
assert qhelp.help_file("en") == qhelp.HELP_FILE and qhelp.help_file("xx") == qhelp.HELP_FILE
colors = [c.name() for c in theme.SOCKET_COLORS.values()]
colors += [c.name() for c in theme.STATUS_COLORS.values()] + [c.name() for _, c in theme.HEADER_COLORS]
colors += [theme.HEADER_DEFAULT.name(), theme.HEADER_VIEWER.name(), theme.HEADER_MISSING.name()]
colors += list(theme.DOCK_STATE_COLORS.values())
section_ids = {}
for path in (qhelp.HELP_FILE, qhelp.help_file("de")):
    with open(path, encoding="utf-8") as f:
        html = f.read().lower()
    missing_colors = sorted({c.lower() for c in colors if c.lower() not in html})
    assert not missing_colors, f"{path} does not show these editor colours: {missing_colors}"
    anchors = set(re.findall(r'id="([^"]+)"', html))
    broken = sorted({a for a in re.findall(r'href="#([^"]+)"', html) if "$" not in a} - anchors)
    assert not broken, f"{path} links to missing sections: {broken}"
    section_ids[path] = anchors
# every translation has the same sections, so the editor's links (e.g. Settings › Help) work in all languages
assert len({frozenset(a) for a in section_ids.values()}) == 1, section_ids
print("help ok")

# --- settings dialog: external tool paths (the user's real settings are restored afterwards) ---
import tempfile

from qgis.core import QgsSettings  # noqa: E402

from qnodes.qgis_nodes import group_library  # noqa: E402
from qnodes.qgis_nodes.tool_settings import save_tool_config, tool_config
from qnodes.ui.scene import MAKE_ROOM_KEY, GraphScene  # noqa: E402
from qnodes.ui.settings_dialog import SettingsDialog

backup = tool_config()
team_backup = group_library.team_library_dir()  # the user's own setting, put back below
make_room_backup = QgsSettings().value(MAKE_ROOM_KEY, None)  # likewise
try:
    save_tool_config({"snap_home": "", "cloudcompare_path": ""})
    home = tempfile.mkdtemp(prefix="qnodes_snap_")
    dlg = SettingsDialog(reg, None, os.path.join(home, "packs"))
    assert {"snap_home", "cloudcompare_path"} <= set(dlg.rows), list(dlg.rows)
    assert dlg.check("snap_home") == (None, "not set")
    dlg.rows["snap_home"].widget.setFilePath(home)
    pump()
    ok, msg = dlg.check("snap_home")
    assert ok is False and "not found" in msg, msg
    os.makedirs(os.path.join(home, "bin"))
    for name in ("gpt", "gpt.exe"):
        open(os.path.join(home, "bin", name), "w").close()
    dlg._refresh_all()
    assert dlg.check("snap_home") == (True, "found")
    assert "found" in dlg.rows["snap_home"].status.text()
    if os.environ.get("QNODES_SCREENSHOT"):
        dlg.show()
        pump()
        dlg.grab().save(os.environ["QNODES_SCREENSHOT"].replace(".png", "_settings.png"))
    team = tempfile.mkdtemp(prefix="qnodes_team_")
    dlg.team_library.setFilePath(team)
    dlg.make_room.setChecked(False)
    dlg.accept()
    assert not GraphScene.make_room_enabled()
    assert tool_config().get("snap_home") == home
    assert group_library.team_library_dir() == team and [f[0] for f in group_library.folders()] == [
        group_library.MINE,
        group_library.TEAM,
    ]
    dlg.deleteLater()
    save_tool_config({"snap_home": ""})
    assert "snap_home" not in tool_config()
    print("settings dialog ok")
finally:
    save_tool_config({k: backup.get(k, "") for k in set(backup) | {"snap_home", "cloudcompare_path"}})
    group_library.set_team_library_dir(team_backup)
    if make_room_backup is None:
        QgsSettings().remove(MAKE_ROOM_KEY)
    else:
        QgsSettings().setValue(MAKE_ROOM_KEY, make_room_backup)
assert tool_config() == backup and group_library.team_library_dir() == team_backup
assert QgsSettings().value(MAKE_ROOM_KEY, None) == make_room_backup

# --- Stop: quick, visible, results of finished nodes kept; Esc stops too ---
from qnodes.core.registry import NodeType
from qnodes.core.sockets import SocketDef, SocketType


def _slow(ctx, inputs):
    for _ in range(600):  # 30 s unless stopped
        if ctx.is_canceled():
            return {}
        time.sleep(0.05)
    return {"out": None}


reg.register(NodeType("test.slow", "Slow", "Test", [], [SocketDef("out", SocketType.ANY)], _slow))
stop_tab = dock.new_graph()
pump()
slow_item = dock.scene.add_node("test.slow", QPointF(0, 0))
dock.scene.connect_to_viewer(slow_item)
pump()
assert dock._escape() is False, "Esc does nothing while idle"
dock.run(RunMode.PREVIEW)
t0 = time.time()
while dock.task is not None and dock.task.current_node != slow_item.node.id and time.time() - t0 < 10:
    pump()
    time.sleep(0.02)
assert dock.task is not None and dock.task.current_node == slow_item.node.id
assert dock._escape() is True
assert dock.status.text().startswith("Stopping"), dock.status.text()
assert not dock.cancel_btn.isEnabled()
t0 = time.time()
while dock.task is not None and time.time() - t0 < 10:
    pump()
    time.sleep(0.02)
stop_seconds = time.time() - t0
pump(20)
print("stop:", f"{stop_seconds:.2f}s", "|", dock.status.text(), "|", slow_item.status)
assert dock.task is None and stop_seconds < 2
assert dock.status.text().startswith("Stopped after"), dock.status.text()
assert slow_item.status == "canceled"
assert not dock.progress.isVisible()
dock.delete_graph(dock.tabs.index(stop_tab), confirm=False)
pump()

# --- Export never leaves a half-written file ---
import glob
import tempfile

from qgis.core import QgsProcessingFeedback

from qnodes.core.registry import NodeContext
from qnodes.core.sampling import SamplingSettings
from qnodes.qgis_nodes import io_nodes

out_dir = tempfile.mkdtemp(prefix="qnodes_export_")


def export_ctx(canceled=False):
    fb = QgsProcessingFeedback()
    if canceled:
        fb.cancel()
    return NodeContext(SamplingSettings.full(), False, out_dir, feedback=fb)


for name in ("trees.gpkg", "trees.shp"):
    target = os.path.join(out_dir, name)
    res = io_nodes._export(export_ctx(), {"layer": pts, "path": target})
    assert res["path"] == target and QgsVectorLayer(target, "t", "ogr").featureCount() == 2000, res
    before = {p: os.path.getmtime(p) for p in glob.glob(os.path.join(out_dir, "trees.*"))}
    try:
        io_nodes._export(export_ctx(canceled=True), {"layer": pts, "path": target})
        raise AssertionError("a stopped export must not succeed")
    except Exception as exc:
        assert "AssertionError" not in type(exc).__name__, exc
    after = {p: os.path.getmtime(p) for p in glob.glob(os.path.join(out_dir, "trees.*"))}
    assert after == before, "a stopped export changed the existing file"
    assert QgsVectorLayer(target, "t", "ogr").featureCount() == 2000
assert not glob.glob(os.path.join(out_dir, ".qnodes-export-*")), "temporary export folders left behind"
print("stop and export ok")

# --- Export formats: the Format field, a file name without an ending, the save dialog ---
from qgis.core import QgsRasterLayer  # noqa: E402

fmt = {f.name: f.choice for f in io_nodes.EXPORT_FORMATS}
assert {"GeoPackage", "Shapefile", "GeoJSON", "CSV, geometry as WKT", "GeoTIFF"} <= set(fmt), fmt
cases = [
    ("vec", io_nodes.AUTOMATIC, "vec.gpkg"),  # the reported case: no ending
    ("vec", fmt["Shapefile"], "vec.shp"),
    ("vec.shp", fmt["GeoPackage"], "vec.gpkg"),  # the chosen format wins over a known ending
    ("v.2026", fmt["GeoJSON"], "v.2026.geojson"),  # an unknown ending is kept, the format's added
    ("pts.csv", fmt["CSV, geometry as WKT"], "pts.csv"),
    ("pts.fgb", io_nodes.AUTOMATIC, "pts.fgb"),
]
for name, choice, expected in cases:
    res = io_nodes._export(
        export_ctx(), {"layer": pts, "path": os.path.join(out_dir, name), "format": choice}
    )
    assert res["path"] == os.path.join(out_dir, expected), (name, res)
    assert QgsVectorLayer(res["path"], "t", "ogr").featureCount() == 2000, res
with open(os.path.join(out_dir, "pts.csv"), encoding="utf-8") as f:
    head = f.readline() + f.readline()
assert "WKT" in head.upper() and "POINT" in head.upper(), head
for name, choice, words in [
    ("x.xyz2", io_nodes.AUTOMATIC, "Choose a Format"),
    ("x", fmt["GeoTIFF"], "raster format"),
    ("", io_nodes.AUTOMATIC, "Choose where to save"),
]:
    try:
        io_nodes._export(
            export_ctx(),
            {"layer": pts, "path": os.path.join(out_dir, name) if name else "", "format": choice},
        )
        raise AssertionError(f"{name!r} must be refused")
    except ValueError as exc:
        assert words in str(exc), exc
dem_src = os.path.join(out_dir, "dem_src.tif")
import processing  # noqa: E402

processing.run(
    "gdal:rasterize",
    {
        "INPUT": pts,
        "BURN": 1,
        "UNITS": 0,
        "WIDTH": 20,
        "HEIGHT": 20,
        "EXTENT": pts.extent(),
        "OUTPUT": dem_src,
    },
)
dem = QgsRasterLayer(dem_src, "dem", "gdal")
res = io_nodes._export(
    export_ctx(), {"layer": dem, "path": os.path.join(out_dir, "dem_out"), "format": io_nodes.AUTOMATIC}
)
assert res["path"].endswith("dem_out.tif") and QgsRasterLayer(res["path"], "d", "gdal").isValid(), res
if "Cloud-optimized GeoTIFF" in fmt:
    res = io_nodes._export(
        export_ctx(),
        {"layer": dem, "path": os.path.join(out_dir, "cog"), "format": fmt["Cloud-optimized GeoTIFF"]},
    )
    from osgeo import gdal  # noqa: E402

    info = gdal.Info(res["path"])
    assert "LAYOUT=COG" in info, info[-400:]
del dem
from osgeo import gdal  # noqa: E402

# the save dialog: the picked file type sets Format and the ending, as one undo step
from qnodes.ui import scene as scene_module  # noqa: E402

exp_node = scene.add_node("qnodes.export", QPointF(1200, 0))
pump()
seen_filters = {}


def fake_save(parent, title, start, filters, selected):
    seen_filters["filters"], seen_filters["selected"] = filters, selected
    return os.path.join(out_dir, "roads"), fmt["Shapefile"].split(" (")[0] + " (*.shp)"


real_save = scene_module.QFileDialog.getSaveFileName
scene_module.QFileDialog.getSaveFileName = fake_save
try:
    scene.browse_file(exp_node, exp_node.node_type.input("path"))
finally:
    scene_module.QFileDialog.getSaveFileName = real_save
values = scene.graph.nodes[exp_node.node.id].values
assert values["path"] == os.path.join(out_dir, "roads.shp") and values["format"] == fmt["Shapefile"], values
assert seen_filters["selected"] == "GeoPackage (*.gpkg)" and "GeoTIFF (*.tif)" in seen_filters["filters"]
assert scene.undo_stack.undoText() == "Choose export file"
print("export formats ok")

# --- Export settings from QGIS's own "Save as" dialogs (vector and raw-data raster) ---
from qgis.core import QgsFeature as _F  # noqa: E402
from qgis.PyQt.QtCore import QTimer  # noqa: E402

from qnodes.core.values import format_value  # noqa: E402
from qnodes.qgis_nodes import export_settings as es  # noqa: E402
from qnodes.ui import export_editor  # noqa: E402

roads = QgsVectorLayer("LineString?crs=EPSG:3857&field=name:string&field=lanes:integer", "Roads", "memory")
feats = []
for i in range(30):
    f = _F(roads.fields())
    f.setAttributes([f"road {i}", i % 4])
    f.setGeometry(QgsGeometry.fromWkt(f"LINESTRING({i * 1000} 0, {i * 1000} 5000)"))
    feats.append(f)
roads.dataProvider().addFeatures(feats)

# the real vector dialog, filled from stored settings, read back
dlg = export_editor.vector_dialog(roads)
stored = {
    "kind": "vector",
    "driver": "GeoJSON",
    "crs": "EPSG:4326",
    "fields": ["name"],
    "export_names": ["NAME"],
}
export_editor.prefill(dlg, stored, os.path.join(out_dir, "roads_dialog"))
got = es.from_vector_dialog(dlg, roads)
dlg.deleteLater()
assert got["driver"] == "GeoJSON" and got["crs"] == "EPSG:4326", got
assert got["fields"] == ["name"] and got["export_names"] == ["NAME"], got
assert got["path"].endswith("roads_dialog"), got
assert "GeoJSON" in got["summary"] and "EPSG:4326" in got["summary"], got["summary"]
# all fields, unrenamed: nothing stored, so fields added later are exported too
dlg = export_editor.vector_dialog(roads)
assert es.from_vector_dialog(dlg, roads)["fields"] is None
dlg.deleteLater()

res = io_nodes._export(export_ctx(), {"layer": roads, "path": got["path"], "settings": got})
assert res["path"] == os.path.join(out_dir, "roads_dialog.geojson"), res
out = QgsVectorLayer(res["path"], "o", "ogr")
assert out.featureCount() == 30 and out.crs().authid() == "EPSG:4326", (
    out.featureCount(),
    out.crs().authid(),
)
assert [f.name() for f in out.fields()] == ["NAME"], [f.name() for f in out.fields()]
# the extent chosen in the dialog filters features (in the dialog's CRS)
clipped = dict(got, crs="", fields=None, export_names=[], extent=[-1, -1, 4500, 6000], driver="GPKG")
res = io_nodes._export(
    export_ctx(), {"layer": roads, "path": os.path.join(out_dir, "few"), "settings": clipped}
)
few = QgsVectorLayer(res["path"], "o", "ogr")
assert res["path"].endswith("few.gpkg") and few.featureCount() == 5, (res, few.featureCount())
assert "layername=few" in few.source() or few.dataProvider().subLayers()[0].split("!!::!!")[1] == "few"
del few, out
try:  # a field chosen in the dialog that no longer arrives
    io_nodes._export(
        export_ctx(), {"layer": roads, "path": got["path"], "settings": dict(got, fields=["gone"])}
    )
    raise AssertionError("a missing field must be reported")
except ValueError as exc:
    assert "gone" in str(exc), exc

# the raster dialog: raw data only; an untouched dialog keeps the full extent and resolution
dem = QgsRasterLayer(dem_src, "dem", "gdal")
rdlg = export_editor.raster_dialog(dem)
from qgis.PyQt.QtWidgets import QRadioButton  # noqa: E402

assert not rdlg.findChild(QRadioButton, "mRenderedModeRadioButton").isEnabled()
export_editor.prefill(rdlg, {"driver": "GTiff"}, os.path.join(out_dir, "dem_dialog.tif"))
rset = es.from_raster_dialog(rdlg, dem)
rdlg.deleteLater()
assert rset["kind"] == "raster" and rset["extent"] is None and rset["resolution"] is None, rset
assert rset["crs"] == "" and rset["path"].endswith("dem_dialog.tif"), rset
rset = dict(
    rset, crs="EPSG:4326", creation_options=["COMPRESS=DEFLATE"], pyramids=[2, 4], pyramids_method="AVERAGE"
)
rset["resolution"] = None
res = io_nodes._export(export_ctx(), {"layer": dem, "path": rset["path"], "settings": rset})
info = gdal.Info(res["path"])
assert "DEFLATE" in info and "Overviews" in info and "4326" in info, info[-600:]
gres = io_nodes._export(
    export_ctx(),
    {"layer": dem, "path": os.path.join(out_dir, "dem_pkg"), "settings": dict(rset, driver="GPKG")},
)
assert gres["path"].endswith("dem_pkg.gpkg") and "dem_pkg" in gdal.Info(gres["path"]), gres
try:  # settings made for a vector, a raster arrives
    io_nodes._export(export_ctx(), {"layer": dem, "path": got["path"], "settings": got})
    raise AssertionError("a kind mismatch must be reported")
except ValueError as exc:
    assert "Open Export settings again" in str(exc), exc

# the node: clicking it opens the dialog for the incoming data; one undo step; the face shows a summary
from qnodes.core.graph import Graph  # noqa: E402

ex_tab = dock._add_tab("Export", Graph(reg))
pump()
escene = ex_tab.scene
enode = escene.add_node("qnodes.export", QPointF(0, 0))
real_source = export_editor.source_layer
export_editor.source_layer = lambda escene_, item_: roads
try:
    shown = {}

    def fake_dialog(layer, current, path):
        shown["layer"], shown["path"] = layer, path
        return got

    assert export_editor.edit(escene, enode, show=fake_dialog)
    values = escene.graph.nodes[enode.node.id].values
    assert shown["layer"] is roads and shown["path"] == "", shown
    assert values["settings"] == got and values["path"] == got["path"], values
    assert escene.undo_stack.undoText() == "Export settings"
    sdef = enode.node_type.input("settings")
    assert format_value(sdef, values["settings"]) == got["summary"]
    assert [s.name for s in escene.dialog_values(enode)] == ["settings"]

    # the real dialog, accepted: it opens filled with the stored settings
    def accept_dialog():
        w = QApplication.activeModalWidget()
        if w is None:
            QTimer.singleShot(50, accept_dialog)
            return
        w.accept()

    QTimer.singleShot(50, accept_dialog)
    again = export_editor.open_dialog(escene, roads, got, got["path"])
    assert again is not None and again["driver"] == "GeoJSON" and again["crs"] == "EPSG:4326", again
    assert again["fields"] == ["name"], again
    escene.clear_value(enode, sdef)
    assert not escene.graph.nodes[enode.node.id].values.get("settings")
    escene.undo_stack.undo()
    assert escene.graph.nodes[enode.node.id].values.get("settings") == got
finally:
    export_editor.source_layer = real_source
# not connected: a message, no dialog
messages = []
escene.message.connect(messages.append)
assert not export_editor.edit(
    escene, enode, show=lambda *a: (_ for _ in ()).throw(AssertionError("no dialog"))
)
escene.message.disconnect(messages.append)
assert messages and "Connect a layer" in messages[-1], messages
del dem
assert not glob.glob(os.path.join(out_dir, ".qnodes-export-*")), "temporary export folders left behind"
print("export settings ok")

# --- drop a node onto a link: it is inserted (one undo step); Alt or a misfit leaves the link alone ---
from qnodes.core.graph import Graph  # noqa: E402

ins_tab = dock._add_tab("Insert", Graph(reg))
pump()
s2 = ins_tab.scene
assert view.scene() is s2
src = s2.add_node("qnodes.vector_input", QPointF(0, 0), {"layer": pts.id()})
out_node = s2.add_node("qnodes.viewer", QPointF(900, 0))
pump()
drag(src.socket(True, "layer").scenePos(), out_node.socket(False, "layer").scenePos())
assert len(s2.graph.links) == 1
the_link = s2.graph.links[0]


def drop_on_link(item, alt=False):
    """Drag a node by its header so that its middle lands on the link's middle.
    alt: Alt is held once the drag has started (Alt+press would pan the view)."""
    li = s2.link_items[s2.graph.links[0]]
    middle = li.path().pointAtPercent(0.5)
    a = item.scenePos() + QPointF(40, 10)
    b = a + (middle - item.sceneBoundingRect().center())
    left, mods = (
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.AltModifier if alt else Qt.KeyboardModifier.NoModifier,
    )
    send(QEvent.Type.MouseButtonPress, a, left)
    for t in (0.3, 0.6, 1.0):
        send(QEvent.Type.MouseMove, a + (b - a) * t, left, mods)
    send(QEvent.Type.MouseButtonRelease, b, Qt.MouseButton.NoButton, mods)


view.frame()
pump()
num2 = s2.add_node("qnodes.number", QPointF(400, 300))
pump()
s2.clearSelection()
num2.setSelected(True)
drop_on_link(num2)
assert s2.graph.links == [the_link], "a node that does not fit is never inserted"
buf2 = s2.add_node("native:buffer", QPointF(400, 400))
pump()
s2.clearSelection()
buf2.setSelected(True)
before_pos = buf2.pos()
drop_on_link(buf2, alt=True)
assert buf2.pos() != before_pos, "the node was moved"
assert s2.graph.links == [the_link], "Alt: move without inserting"
# somewhere clear: the Number node slid out from under the Alt-dropped Buffer, maybe to (400, 400)
buf2.setPos(QPointF(400, 900))
view.frame()
pump()
s2.clearSelection()
buf2.setSelected(True)
drop_on_link(buf2)
links = sorted((lnk.from_node, lnk.from_socket, lnk.to_node, lnk.to_socket) for lnk in s2.graph.links)
bid, sid, vid = buf2.node.id, src.node.id, out_node.node.id
print("inserted:", links)
assert links == sorted([(sid, "layer", bid, "INPUT"), (bid, "OUTPUT", vid, "layer")]), links
assert s2.undo_stack.undoText() == "Insert node"
assert not any(li.insert_hint for li in s2.link_items.values()), "the highlight goes away"
s2.undo_stack.undo()
pump()
assert [(lnk.from_node, lnk.to_node) for lnk in s2.graph.links] == [(sid, vid)], "one undo restores the link"
s2.undo_stack.redo()
pump()
assert len(s2.graph.links) == 2
print("insert on link ok")

# --- make room: nodes never end up on top of each other ---
real_make_room = GraphScene.__dict__["make_room_enabled"]  # the staticmethod itself
GraphScene.make_room_enabled = staticmethod(lambda: True)  # whatever the user's setting is


def overlapping(scene_):
    items = list(scene_.node_items.values())
    return [
        (a.node.id, b.node.id)
        for i, a in enumerate(items)
        for b in items[i + 1 :]
        if a.sceneBoundingRect().intersects(b.sceneBoundingRect())
    ]


try:
    s2.finish_animation()
    assert not overlapping(s2), overlapping(s2)
    src_r, buf_r, out_r = (s2.node_items[n].sceneBoundingRect() for n in (sid, bid, vid))
    assert src_r.right() < buf_r.left() < buf_r.right() < out_r.left(), (src_r, buf_r, out_r)
    # a new node right on top of another: the other slides away, the new one stays, one undo
    s2.clearSelection()
    target = s2.node_items[vid]
    where = target.pos()
    steps = s2.undo_stack.count()
    new = s2.add_node("qnodes.number", where)
    s2.finish_animation()
    assert new.pos() == where and s2.node_items[vid].pos() != where, "the old node moved, not the new one"
    s2.finish_animation()
    assert not overlapping(s2), overlapping(s2)
    assert tuple(s2.graph.nodes[vid].position) == (
        round(s2.node_items[vid].pos().x(), 1),
        round(s2.node_items[vid].pos().y(), 1),
    ), "the model has the new place"
    assert s2.undo_stack.count() == steps + 1
    s2.undo_stack.undo()
    pump()
    assert s2.node_items[vid].pos() == where, "one undo puts it back"
    # a duplicate goes below what it would cover
    s2.clearSelection()
    s2.node_items[bid].setSelected(True)
    count = len(s2.node_items)
    s2.duplicate_selected()
    pump()
    assert len(s2.node_items) == count + 1 and not overlapping(s2), overlapping(s2)
    # switched off: nothing moves
    GraphScene.make_room_enabled = staticmethod(lambda: False)
    on_top = s2.add_node("qnodes.number", s2.node_items[sid].pos())
    assert overlapping(s2), "with the setting off, nodes may cover each other"
    print("make room ok")
finally:
    GraphScene.make_room_enabled = real_make_room

# --- the add-node search: groups ---
from qnodes.ui.search import NodeSearch  # noqa: E402

search = NodeSearch(reg)
tops = [search.tree.topLevelItem(i) for i in range(search.tree.topLevelItemCount())]
names = [t.data(0, Qt.ItemDataRole.UserRole + 1) for t in tops]
print("search groups:", names)
assert names[:4] == ["Favourites", "Input & output", "Vector", "Raster"], names
assert "Style" in names and tops[0].isExpanded() and not tops[2].isExpanded()
assert tops[2].text(0).startswith("▸") and tops[0].text(0).startswith("▾")
vector_subs = [tops[2].child(i).data(0, Qt.ItemDataRole.UserRole + 1) for i in range(tops[2].childCount())]
assert "Vector geometry" in vector_subs and "Vector overlay" in vector_subs, vector_subs
first = search.tree.currentItem()
assert first.data(0, Qt.ItemDataRole.UserRole) == "qnodes.vector_input", first.text(0)
search.tree.setCurrentItem(tops[2])
search.accept_current()  # Enter / click on a group opens it
assert tops[2].isExpanded() and tops[2].text(0).startswith("▾")
search.edit.setText("buffer")
current = search.tree.currentItem()
assert current.data(0, Qt.ItemDataRole.UserRole) == "native:buffer", current.text(0)
assert current.parent().data(0, Qt.ItemDataRole.UserRole + 1) == "Vector"
chosen = []
search.chosen.connect(chosen.append)
search.accept_current()
assert chosen == ["native:buffer"]
raster_only = NodeSearch(reg, filter_fn=lambda t: t.category.endswith("Raster terrain analysis"))
heads = [raster_only.tree.topLevelItem(i) for i in range(raster_only.tree.topLevelItemCount())]
assert [h.data(0, Qt.ItemDataRole.UserRole + 1) for h in heads] == ["Raster"] and heads[0].isExpanded()
raster_only.close()
print("search groups ok")

# --- previews of a node that makes data (random points): every sample mode, again and again ---
# Freeing the full layer in the middle of a run once left the Viewer's copy deleted
# ("wrapped C/C++ object of type QgsVectorLayer has been deleted"), now and then.
import traceback  # noqa: E402

caught = []
sys.excepthook = lambda t, v, tb: caught.append("".join(traceback.format_exception(t, v, tb)))
gen_graph = Graph(reg)
gen_graph.add_node(
    "native:randompointsinextent",
    id="rp",
    values={"EXTENT": "0,1000,0,1000 [EPSG:3857]", "POINTS_NUMBER": 200, "TARGET_CRS": "EPSG:3857"},
)
gen_graph.add_node("qnodes.viewer", id="v")
gen_graph.connect("rp", "OUTPUT", "v", "layer")
gen_tab = dock._add_tab("Generated", gen_graph)
pump()
counts = {}
for _ in range(5):
    for i in range(dock.mode_combo.count()):
        dock.mode_combo.setCurrentIndex(i)
        if dock.mode_combo.currentData() == "first_n":
            dock.fraction_spin.setValue(10)
        run_and_wait()
        shown_layer = QgsProject.instance().mapLayer(dock.viewer_layers.get((gen_tab.id, "v"), ""))
        counts[dock.mode_combo.currentText()] = shown_layer.featureCount() if shown_layer else None
    dock.cancel()  # also free what the runs left behind between rounds
sys.excepthook = sys.__excepthook__
print("generated previews:", counts)
assert not caught, caught[0]
assert counts["First N features"] == 10 and counts["Full data"] == 200, counts
assert 10 <= counts["Random %"] <= 40 and counts["Preview region"] == 20, counts

# --- node groups: Ctrl+G, run, edit inside, "+" socket, pickers, copy, ungroup ---
from qgis.PyQt.QtGui import QKeyEvent  # noqa: E402

from qnodes.core import nodegroups  # noqa: E402

grp_graph = Graph(reg)
grp_graph.add_node("qnodes.vector_input", id="in", values={"layer": pts.id()}, position=(0.0, 0.0))
grp_graph.add_node("native:buffer", id="buf", values={"DISTANCE": 5.0}, position=(300.0, 0.0))
grp_graph.add_node("native:centroids", id="cen", position=(600.0, 0.0))
grp_graph.add_node("qnodes.viewer", id="v", position=(900.0, 0.0))
grp_graph.connect("in", "layer", "buf", "INPUT")
grp_graph.connect("buf", "OUTPUT", "cen", "INPUT")
grp_graph.connect("cen", "OUTPUT", "v", "layer")
grp_tab = dock._add_tab("Groups", grp_graph)
gs = grp_tab.scene
pump()
run_and_wait()
before_count = QgsProject.instance().mapLayer(dock.viewer_layers[(grp_tab.id, "v")]).featureCount()


def key(k, mods=Qt.KeyboardModifier.NoModifier):
    view.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, k, mods))
    pump()


gs.clearSelection()
gs.node_items["buf"].setSelected(True)
gs.node_items["cen"].setSelected(True)
key(Qt.Key.Key_G, Qt.KeyboardModifier.ControlModifier)
assert gs.undo_stack.undoText() == "Group", gs.undo_stack.undoText()
(gnode,) = [n for n in gs.graph.nodes.values() if n.type_id.startswith("group:")]
assert set(gs.graph.nodes) == {"in", "v", gnode.id}
gitem = gs.node_items[gnode.id]
assert gitem.title == "Group 1" and len(gitem.node_type.inputs) == 1 and len(gitem.node_type.outputs) == 1
run_and_wait()
shown = QgsProject.instance().mapLayer(dock.viewer_layers[(grp_tab.id, "v")])
assert shown.featureCount() == before_count, (shown.featureCount(), before_count)
assert gitem.status in ("ok", "cached"), (gitem.status, dock.status.text())
assert (grp_tab.id, "v") in dock.viewer_layers

# Tab on the selected group node: its inside; results and breadcrumbs follow
key(Qt.Key.Key_Tab)
assert gs.path == [gnode.id] and set(gs.node_items) >= {"buf", "cen"}, gs.path
assert gs.node_items["buf"].status in ("ok", "cached"), gs.node_items["buf"].status
assert view.crumbs.isVisible() and "Group 1" in view.crumbs.text() and "Groups" in view.crumbs.text()
assert [layer.name() for layer in gs.upstream_layers("buf", "INPUT")] == ["Trees"]  # pickers see through
# the "+" socket of Group Input: a new group input (Distance), filled with the current value
gin = next(i for i in gs.node_items.values() if i.node.type_id == nodegroups.GROUP_INPUT)
gs.begin_edit()
assert gs.connect_sockets(
    gin.socket(True, nodegroups.NEW_SOCKET), gs.node_items["buf"].socket(False, "DISTANCE")
)
gs.end_edit("Connect")
group = gs.root.groups[nodegroups.group_id_of(gnode.type_id)]
assert [s.name for s in group.inputs][-1] == "distance" and group.inputs[-1].default == 5.0, group.inputs
gs.set_value("cen", "ALL_PARTS", True)
assert gs.path == [gnode.id]
gs.undo_stack.undo()  # undo stays inside the group
assert gs.path == [gnode.id] and not gs.graph.nodes["cen"].values.get("ALL_PARTS")
key(Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)  # Ctrl+Tab is left to QGIS
assert gs.path == [gnode.id]
key(Qt.Key.Key_U)  # back out
assert gs.path == [] and not view.crumbs.isVisible()
gitem = gs.node_items[gnode.id]
assert [s.name for s in gitem.node_type.inputs] == [group.inputs[0].name, "distance"]
gs.set_value(gnode.id, "distance", 50.0)  # the group node's own field drives the inner buffer
run_and_wait()
assert gs.results[f"{gnode.id}/buf"].status.value == "ok", gs.results
assert gs.node_items[gnode.id].status == "ok", dock.status.text()

# copy the group node into another graph: the group comes along
gs.clearSelection()
gitem.setSelected(True)
copied = gs._copy_data([gitem])
other = dock._add_tab("Other", Graph(reg))
other.scene._paste_data(copied, at=QPointF(0, 0))
(pasted,) = [n for n in other.scene.root.nodes.values() if n.type_id == gnode.type_id]
assert nodegroups.group_id_of(gnode.type_id) in other.scene.root.groups
dock.activate(dock.tabs.index(grp_tab))
# saved with the project and read back
again = Graph.from_dict(json.loads(json.dumps(gs.root.to_dict())), reg)
assert again.to_dict() == gs.root.to_dict()

# ungroup: the nodes come back, linked as before
gs.clearSelection()
gs.node_items[gnode.id].setSelected(True)
key(Qt.Key.Key_G, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
assert {"buf", "cen"} <= set(gs.graph.nodes) and not gs.root.groups, list(gs.graph.nodes)
assert gs.graph.nodes["buf"].values["DISTANCE"] == 50.0  # the group node's value moved in
run_and_wait()
assert gs.node_items["cen"].status in ("ok", "cached") and gs.node_items["v"].status in ("ok", "cached")
gs.undo_stack.undo()
assert gs.root.groups and gnode.id in gs.graph.nodes
# nodes with no links: the group node has no sockets, but still a body, and any
# double-click on it (the header too) opens it
loose_a = gs.add_node("native:centroids", QPointF(0, 900))
loose_b = gs.add_node("native:buffer", QPointF(300, 900))
gs.clearSelection()
loose_a.setSelected(True)
loose_b.setSelected(True)
loose = gs.group_selected()
assert not loose.node_type.inputs and not loose.node_type.outputs
assert loose.height > theme.HEADER_HEIGHT + theme.ROW_HEIGHT / 2, loose.height
assert gs.group_size(loose.node.id) == 2


class _DoubleClick:  # what NodeItem reads from a QGraphicsSceneMouseEvent
    def __init__(self, pos):
        self._pos = pos

    def pos(self):
        return self._pos

    def accept(self):
        pass


loose.mouseDoubleClickEvent(_DoubleClick(QPointF(loose.width / 2, theme.HEADER_HEIGHT / 2)))  # header
pump()
assert gs.path == [loose.node.id], gs.path
gs.exit_group()
print("node groups ok")

# --- group polish and library: socket names, save to library, add from the search, clean up ---
from qnodes.core import grouplib  # noqa: E402

lib_root = tempfile.mkdtemp(prefix="qnodes_lib_")
lib_folders = [
    (group_library.MINE, os.path.join(lib_root, "mine")),
    (group_library.TEAM, os.path.join(lib_root, "team")),
]
real_folders, real_library = group_library.folders, grouplib.current()
group_library.folders = lambda: lib_folders  # never the user's real library
grouplib.set_library(grouplib.Library(lib_folders))
try:
    dock.activate(dock.tabs.index(grp_tab))
    gs.clearSelection()
    gitem = gs.node_items[gnode.id]
    gs.enter_group(gitem)
    gin = next(i for i in gs.node_items.values() if i.node.type_id == nodegroups.GROUP_INPUT)
    first = gin.node_type.outputs[0]
    gs.rename_group_socket(gin, first, "Trees in")
    assert gs.undo_stack.undoText() == "Rename group socket"
    group = gs.root.groups[nodegroups.group_id_of(gnode.type_id)]
    assert group.inputs[0].label == "Trees in" and group.inputs[0].name == first.name
    gs.exit_group()
    gitem = gs.node_items[gnode.id]
    assert gitem.node_type.inputs[0].display_name == "Trees in" and gs.graph.links_into(gnode.id, first.name)

    # save to the team library (asked which library), then use it in another graph
    path = view.save_to_library(gitem, choose=lambda names: group_library.TEAM)
    assert path and path.startswith(lib_folders[1][1]) and os.path.exists(path), path
    fresh = dock._add_tab("Fresh", Graph(reg))
    offered = {t.id: t for t in fresh.scene.registry}
    lib_type = "grouplib:" + group.id
    assert lib_type in offered and offered[lib_type].label == group.name, sorted(offered)[:5]
    from qnodes.core.groups import group_of  # noqa: E402

    assert group_of(offered[lib_type].category) == ("Node groups", "Library")
    added = fresh.scene.add_node(lib_type, QPointF(0, 0))
    assert added.node.type_id == gnode.type_id and group.id in fresh.scene.root.groups
    assert fresh.scene.undo_stack.undoText().startswith("Add")
    fresh.scene.undo_stack.undo()  # the group goes again with the node
    assert group.id not in fresh.scene.root.groups
    # a second save asks before replacing another group's file of the same name
    other_group = fresh.scene.add_node(lib_type, QPointF(0, 0))
    og = fresh.scene.root.groups[group.id]
    assert (
        view.save_to_library(other_group, choose=lambda n: group_library.TEAM) == path
    )  # same group: replaced

    # unused groups: offered for removal, then gone
    dock.activate(dock.tabs.index(fresh))
    fresh.scene.clearSelection()
    fresh.scene.node_items[other_group.node.id].setSelected(True)
    fresh.scene.delete_selected()
    assert fresh.scene.unused_groups() == [og.id]
    fresh.scene.remove_unused_groups()
    assert not fresh.scene.root.groups and lib_type in {t.id for t in fresh.scene.registry}
    fresh.scene.undo_stack.undo()
    assert og.id in fresh.scene.root.groups
finally:
    group_library.folders = real_folders
    grouplib.set_library(real_library)
dock.activate(dock.tabs.index(grp_tab))
print("group library ok")

# --- trust: graphs from a project or file ask once before writing files, running tools, ... ---
from qgis.core import QgsSettings  # noqa: E402

from qnodes.core import trust  # noqa: E402
from qnodes.ui import dock as dock_module  # noqa: E402

saved_trust = QgsSettings().value(dock_module.TRUST_KEY, None)  # the user's own list, put back below
QgsSettings().remove(dock_module.TRUST_KEY)
try:
    shared = Graph(reg)
    shared.add_node("qnodes.vector_input", id="in", values={"layer": pts.id()})
    shared.add_node("qnodes.export", id="out", values={"path": os.path.join(out_dir, "shared.gpkg")})
    shared.connect("in", "layer", "out", "layer")
    asked = []
    answer = [False]

    def fake_confirm(tab, found):
        asked.append([r.what for r in found])
        return answer[0]

    dock.confirm_trust = fake_confirm
    (shared_tab,) = dock.import_data(shared.to_dict(), "Shared")
    assert not shared_tab.trusted
    run_and_wait()
    assert len(asked) == 1 and "writes a file" in asked[0][0], asked
    assert "not trusted" in dock.status.text() and shared_tab.last_run is None, dock.status.text()
    dock.run(RunMode.AUTO)  # live: no second question after a no
    assert len(asked) == 1 and dock.task is None
    answer[0] = True
    run_and_wait()  # Run asks again; yes runs and is remembered
    assert len(asked) == 2 and shared_tab.trusted and shared_tab.last_run is not None
    assert trust.fingerprint(shared_tab.scene.graph, trust.risks(shared_tab.scene.graph, reg)) in (
        dock.trusted_prints()
    )
    # the same graph again (e.g. reopening the project): remembered, no question
    (again_tab,) = dock.import_data(shared.to_dict(), "Shared again")
    run_and_wait()
    assert len(asked) == 2 and again_tab.last_run is not None
    # its risky part changed: asked again
    again_tab.scene.set_value("out", "path", os.path.join(out_dir, "elsewhere.gpkg"))
    answer[0] = False
    run_and_wait()
    assert len(asked) == 3 and "elsewhere.gpkg" in asked[-1][0], asked
    # a duplicate of an untrusted graph is not trusted either; your own new graphs are
    assert not dock.duplicate_graph(dock.tabs.index(again_tab)).trusted
    own = dock._add_tab("Own", Graph.from_dict(shared.to_dict(), reg))  # made here, e.g. New graph
    assert own.trusted and dock.new_graph().trusted
    dock.activate(dock.tabs.index(own))
    run_and_wait()
    assert len(asked) == 3 and own.last_run is not None, dock.status.text()
finally:
    del dock.confirm_trust
    if saved_trust is None:
        QgsSettings().remove(dock_module.TRUST_KEY)
    else:
        QgsSettings().setValue(dock_module.TRUST_KEY, saved_trust)
print("trust ok")

# --- the sample share box shows its number (Qt 6 squeezed it to 1 px with the dock's style) ---
from qgis.PyQt.QtWidgets import QDoubleSpinBox, QToolBar, QWidget  # noqa: E402

from qnodes.ui import theme  # noqa: E402

host = QWidget()
host.setStyleSheet(theme.DOCK_QSS)
bar = QToolBar(host)
bar.setObjectName("QNodesToolbar")
share = QDoubleSpinBox()
share.setSuffix(" %")
share.setValue(10.0)
share.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
share.setFixedWidth(72)
bar.addWidget(share)
host.show()
for _ in range(5):
    app.processEvents()
assert share.lineEdit().width() > 40, share.lineEdit().width()
host.deleteLater()
print("sample box ok")

# --- full screen and a floating window that can be maximized (second screens) ---
from qgis.PyQt.QtWidgets import QMainWindow  # noqa: E402

win = QMainWindow()
win.setCentralWidget(QWidget())
win.resize(1000, 700)
fdock = QNodesDock(None, reg, win)
win.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, fdock)
win.show()
pump()
assert not fdock.isFloating() and not fdock.is_full_screen()
fdock.toggle_full_screen()
pump()
assert fdock.isFloating() and fdock.isFullScreen(), (fdock.isFloating(), fdock.windowState())
assert fdock.windowType() == Qt.WindowType.Window
assert fdock.full_screen_btn.isChecked()
fdock.toggle_full_screen()
pump()
assert not fdock.isFloating() and not fdock.is_full_screen() and not fdock.full_screen_btn.isChecked()


def press(widget, k):
    app.sendEvent(widget, QKeyEvent(QEvent.Type.KeyPress, k, Qt.KeyboardModifier.NoModifier))
    pump(3)


fdock.view.setFocus()
press(fdock.view, Qt.Key.Key_F11)
assert fdock.isFullScreen(), "F11 in the editor"
press(fdock.view, Qt.Key.Key_Escape)
assert not fdock.is_full_screen() and not fdock.isFloating(), "Esc leaves full screen"

fdock.setFloating(True)  # floated by hand: a real window with a maximize button
pump()
assert fdock.windowType() == Qt.WindowType.Window, fdock.windowFlags()
assert fdock.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint
assert fdock.parentWidget() is win  # still owned by QGIS


def grip_click(widget, kind):
    pos = QPointF(widget.width() - 3, widget.height() / 2)
    glob = QPointF(widget.mapToGlobal(pos.toPoint()))
    L = Qt.MouseButton.LeftButton
    app.sendEvent(widget, QMouseEvent(kind, pos, glob, L, L, Qt.KeyboardModifier.NoModifier))
    pump(3)


# empty space of the bars works like a title bar: double-click maximizes, again restores
grip_click(fdock.graph_bar, QEvent.Type.MouseButtonDblClick)
assert fdock.isMaximized(), "double-click on the graph bar"
grip_click(fdock.graph_bar, QEvent.Type.MouseButtonDblClick)
assert not fdock.isMaximized()
fdock.toggle_full_screen()  # from floating: back to the same floating window
pump()
assert fdock.isFullScreen()
fdock.toggle_full_screen()
pump()
assert fdock.isFloating() and not fdock.isFullScreen()
assert fdock._dock_back_action.isVisible()  # shown while floating
fdock.dock_back()
pump()
assert not fdock.isFloating() and fdock.windowType() != Qt.WindowType.Window
assert not fdock._dock_back_action.isVisible()
fdock.toggle_full_screen()  # Dock back from full screen
pump()
fdock.dock_back()
pump()
assert not fdock.isFloating() and not fdock.is_full_screen()
grip_click(fdock.graph_bar, QEvent.Type.MouseButtonDblClick)  # docked: the bar is just a bar
assert not fdock.isFloating() and not fdock.isMaximized()
fdock.shutdown()
win.close()
print("full screen ok")

# --- frames and comments ---
from qnodes.core.graph import Graph as _Graph  # noqa: E402
from qnodes.ui.frames import TITLE_HEIGHT, CommentItem, FrameItem  # noqa: E402

dock.new_graph()
pump()
fsc = dock.scene
n1 = fsc.add_node("qnodes.number", QPointF(0, 0))
n2 = fsc.add_node("qnodes.number", QPointF(0, 160))
out = fsc.add_node("qnodes.number", QPointF(700, 0))
fsc.clearSelection()
n1.setSelected(True)
n2.setSelected(True)
view.setFocus()
key(Qt.Key.Key_J, Qt.KeyboardModifier.ControlModifier)
frames = [i for i in fsc.frame_items.values() if isinstance(i, FrameItem)]
assert len(frames) == 1, fsc.frame_items
fr = frames[0]
fr._editor.widget().setText("Inputs")
fr._editor.widget().finish(True)
pump()
assert fr.frame.title == "Inputs"
assert fr.area().contains(n1.sceneBoundingRect()) and fr.area().contains(n2.sceneBoundingRect())
view.frame()
pump()

# drag the frame by its title: the nodes inside come along, one undo puts all back
p1, p2, p3 = n1.pos(), n2.pos(), out.pos()
grab = fr.area().topLeft() + QPointF(fr.w / 2, TITLE_HEIGHT / 2)
fsc.clearSelection()
drag(grab, grab + QPointF(120, 60))
fsc.finish_animation()
assert fr.isSelected()
assert n1.pos() == p1 + QPointF(120, 60) and n2.pos() == p2 + QPointF(120, 60), (n1.pos(), p1)
assert out.pos() == p3
assert n1.node.position == (round(n1.x(), 1), round(n1.y(), 1)) and tuple(fr.frame.rect) == fr.model_rect()
fsc.undo_stack.undo()
pump()
fr = fsc.frame_items[fr.frame.id]
n1, n2 = fsc.node_items[n1.node.id], fsc.node_items[n2.node.id]
assert n1.pos() == p1 and n2.pos() == p2 and fr.frame.title == "Inputs"

# inside a frame the canvas still selects with a rectangle (the frame does not move)
rect_before = tuple(fr.frame.rect)
fsc.clearSelection()
corner = fr.area().topLeft() + QPointF(8, TITLE_HEIGHT + 4)
drag(corner, fr.area().bottomRight() - QPointF(8, 8))
assert tuple(fr.frame.rect) == rect_before
assert {i.node.id for i in fsc.selected_nodes()} == {n1.node.id, n2.node.id}, fsc.selectedItems()

# resize from the bottom-right corner
w, h = fr.w, fr.h
grip = fr.area().bottomRight() - QPointF(4, 4)
drag(grip, grip + QPointF(80, 40))
assert abs(fr.w - (w + 80)) < 1 and abs(fr.h - (h + 40)) < 1 and fr.frame.rect[2] == round(fr.w, 1)

# a comment: Shift+C, type, height follows the text
fsc.clearSelection()
view.setFocus()
key(Qt.Key.Key_C, Qt.KeyboardModifier.ShiftModifier)
notes = [i for i in fsc.frame_items.values() if isinstance(i, CommentItem)]
assert len(notes) == 1 and notes[0].editing
note = notes[0]
note.text_item.setPlainText("Check the CRS first.\nThen run the full data.")
note.finish_edit(True)
pump()
assert fsc.graph.frames[note.frame.id].text == "Check the CRS first.\nThen run the full data."
assert note.h > 45 and fsc.graph.frames[note.frame.id].rect[3] == round(note.h, 1)
fsc.set_color([note], "teal")
assert fsc.graph.frames[note.frame.id].color == "teal"
fsc.clearSelection()
note.setSelected(True)
fsc.duplicate_selected()
pump()
assert len([f for f in fsc.graph.frames.values() if f.kind == "comment"]) == 2

# saved with the graph
back = _Graph.from_dict(fsc.root.to_dict(), reg)
assert {f.kind for f in back.frames.values()} == {"frame", "comment"} and len(back.frames) == 3

# deleting a frame keeps its nodes
fr = next(i for i in fsc.frame_items.values() if isinstance(i, FrameItem))
fsc.clearSelection()
fr.setSelected(True)
count = len(fsc.graph.nodes)
fsc.delete_selected()
assert fr.frame.id not in fsc.graph.frames and len(fsc.graph.nodes) == count, (count, len(fsc.graph.nodes))

# Ctrl+J and Shift+C are the editor's while it has focus (QGIS has Ctrl+J too)
override = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_J, Qt.KeyboardModifier.ControlModifier)
assert view.event(override) and override.isAccepted()
print("frames and comments ok")

# --- reroute points ---
from qnodes.core.nodegroups import REROUTE, flatten  # noqa: E402
from qnodes.ui.items import RerouteItem  # noqa: E402

dock.new_graph()
pump()
rsc = dock.scene
rlayer = QgsVectorLayer("Point?crs=EPSG:3857&field=kind:string", "Wells", "memory")
feats = []
for i in range(30):
    f = QgsFeature(rlayer.fields())
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i * 10, 0)))
    f.setAttributes(["a" if i % 2 else "b"])
    feats.append(f)
rlayer.dataProvider().addFeatures(feats)
QgsProject.instance().addMapLayer(rlayer)
src = rsc.add_node("qnodes.vector_input", QPointF(0, 0), {"layer": rlayer.id()})
bufr = rsc.add_node("native:buffer", QPointF(500, 0))
viewr = rsc.add_node("qnodes.viewer", QPointF(850, 0))
numr = rsc.add_node("qnodes.number", QPointF(0, 300))
rsc.graph.connect(src.node.id, "layer", bufr.node.id, "INPUT")
rsc.graph.connect(bufr.node.id, "OUTPUT", viewr.node.id, "layer")
rsc._rebuild()
view.frame()
pump()
link = next(lnk for lnk in rsc.graph.links if lnk.to_node == bufr.node.id)
li = rsc.link_items[link]
mid = li.path().pointAtPercent(0.5)
rr = rsc.add_reroute(link, mid)
assert isinstance(rr, RerouteItem) and rr.passes is not None and rr.passes.type.value == "vector"
ids = {(lnk.from_node, lnk.to_node) for lnk in rsc.graph.links}
assert (src.node.id, rr.node.id) in ids and (rr.node.id, bufr.node.id) in ids
flat = flatten(rsc.root).graph
assert (src.node.id, bufr.node.id) in {(lnk.from_node, lnk.to_node) for lnk in flat.links}
# field pickers see the layer through the reroute
assert [lay.name() for lay in rsc.upstream_layers(bufr.node.id, "INPUT")], "picker through reroute"
# only fitting links: a number output cannot go into a reroute that carries layers into Buffer
src_items = {i.node.id: i for i in rsc.node_items.values()}
num_out = src_items[numr.node.id].socket(True, "value")
assert not rsc._compatible(num_out, rr.socket(False, "input"))
assert rsc._compatible(rr.socket(True, "output"), src_items[bufr.node.id].socket(False, "INPUT"))
assert not rsc._compatible(rr.socket(True, "output"), src_items[bufr.node.id].socket(False, "DISTANCE"))

# drag it: it moves (it is not inserted anywhere, links follow)
start = rr.sceneBoundingRect().center()
drag(start, start + QPointF(0, 120))
rsc.finish_animation()
rr = rsc.node_items[rr.node.id]
assert abs(rr.node.position[1] - (mid.y() - 8 + 120)) < 2, rr.node.position
assert len(rsc.graph.links) == 3

# a run goes straight through
run_and_wait()
assert rsc.node_items[bufr.node.id].status in ("ok", "cached"), rsc.node_items[bufr.node.id].status
assert rsc.node_items[viewr.node.id].status in ("ok", "cached")

# Shift + right-drag across the link after Buffer: one more reroute
link2 = next(lnk for lnk in rsc.graph.links if lnk.to_node == viewr.node.id)
m2 = rsc.link_items[link2].path().pointAtPercent(0.5)
R = Qt.MouseButton.RightButton
S = Qt.KeyboardModifier.ShiftModifier


def rsend(kind, sp, buttons):
    vp = view.viewport()
    p = QPointF(view.mapFromScene(sp))
    ev = QMouseEvent(kind, p, QPointF(vp.mapToGlobal(p.toPoint())), R, buttons, S)
    QApplication.sendEvent(vp, ev)
    pump(2)


rsend(QEvent.Type.MouseButtonPress, m2 + QPointF(0, -60), R)
rsend(QEvent.Type.MouseMove, m2, R)
rsend(QEvent.Type.MouseMove, m2 + QPointF(0, 60), R)
rsend(QEvent.Type.MouseButtonRelease, m2 + QPointF(0, 60), Qt.MouseButton.NoButton)
reroutes = [n for n in rsc.graph.nodes.values() if n.type_id == REROUTE]
assert len(reroutes) == 2, reroutes
assert len(rsc.graph.links) == 4

# deleting reroute points keeps the links (one undo step each way)
rsc.clearSelection()
for n in reroutes:
    rsc.node_items[n.id].setSelected(True)
rsc.delete_selected()
assert not [n for n in rsc.graph.nodes.values() if n.type_id == REROUTE]
assert {(lnk.from_node, lnk.to_node) for lnk in rsc.graph.links} == {
    (src.node.id, bufr.node.id),
    (bufr.node.id, viewr.node.id),
}
rsc.undo_stack.undo()
assert len([n for n in rsc.graph.nodes.values() if n.type_id == REROUTE]) == 2
# offered in the add-node search too
assert REROUTE in {t.id for t in rsc.registry}
print("reroute points ok")

# ♥ on the toolbar › Support QNodes: one button per support link, opening only that link
from qgis.PyQt.QtWidgets import QToolButton

from qnodes.core import support
from qnodes.ui.support_dialog import SupportDialog

# (whether it fits depends on fonts: offscreen ones are wide, so only check that it is there)
# a build without support links (company edition) has no button
assert (dock.findChild(QToolButton, "QNodesSupport") is dock.support_btn) == support.enabled()
assert "Support QNodes" in dock.support_btn.toolTip()
opened = []
sdlg = SupportDialog(dock, opener=opened.append)
assert set(sdlg.buttons) == {link.id for link in support.LINKS}
for link in support.LINKS[:1]:
    sdlg.buttons[link.id].click()
    assert opened == [link.url], opened
sdlg.deleteLater()
print("support dialog ok")

# a narrow dock shows the labelled buttons as icons only, so nothing hides in the » overflow
style = Qt.ToolButtonStyle
dock.resize(500, 820)
pump(20)
assert dock._compact, dock.toolbar.sizeHint().width()
assert dock.preview_btn.toolButtonStyle() == style.ToolButtonIconOnly
assert "Run the graph" in dock.preview_btn.toolTip()
dock.resize(3000, 820)
pump(20)
assert not dock._compact, (dock.toolbar.width(), dock.toolbar.sizeHint().width())
assert dock.preview_btn.toolButtonStyle() == style.ToolButtonTextBesideIcon
dock.resize(1500, 820)
pump(20)
print("narrow toolbar ok")

# a layer dragged in from the Layers panel is taken as a copy: the panel drags with "move",
# and a drop that answers "move" makes it delete the layer from the tree and the project
from qgis.core import QgsLayerTreeModel
from qgis.PyQt.QtGui import QDropEvent

tree_model = QgsLayerTreeModel(QgsProject.instance().layerTreeRoot())
tree_index = tree_model.node2index(QgsProject.instance().layerTreeRoot().findLayer(pts.id()))
centre = QPointF(view.viewport().rect().center())
move, copy = Qt.DropAction.MoveAction, Qt.DropAction.CopyAction
for offered, answer in ((copy | move, copy), (move, Qt.DropAction.IgnoreAction)):
    before = set(view.gscene.graph.nodes)
    drop = QDropEvent(
        centre,
        offered,
        tree_model.mimeData([tree_index]),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    if offered == move:
        assert drop.proposedAction() == move  # what the old code answered
    view.dropEvent(drop)
    assert drop.isAccepted() and drop.dropAction() == answer, (offered, drop.dropAction())
    added = [view.gscene.graph.nodes[n] for n in set(view.gscene.graph.nodes) - before]
    assert [n.values.get("layer") for n in added] == [pts.id()], [n.values for n in added]
assert QgsProject.instance().mapLayer(pts.id()) is not None
print("layer drop is a copy ok")

# deleting a graph removes its preview group, but never a layer the user put in that group
mine = QgsVectorLayer("Point?crs=EPSG:3857", "Mine", "memory")
QgsProject.instance().addMapLayer(mine, False)
mine_id, gone_group_name = mine.id(), None
gone_tab = dock.new_graph()
gone_group = dock._preview_group(gone_tab)
gone_group.addLayer(mine)
gone_group_name = gone_group.name()
empty_tab = dock.new_graph()
empty_group_name = dock._preview_group(empty_tab).name()
dock.delete_graph(dock.tabs.index(gone_tab), confirm=False)
dock.delete_graph(dock.tabs.index(empty_tab), confirm=False)
pump()
assert QgsProject.instance().mapLayer(mine_id) is not None, "the user's layer was removed"
kept = QgsProject.instance().layerTreeRoot().findLayer(mine_id)
assert kept is not None and kept.parent().name() == gone_group_name
preview_top = QgsProject.instance().layerTreeRoot().findGroup("QNodes Preview")
assert empty_group_name not in [c.name() for c in preview_top.children()], "an empty preview group stays"
print("deleting a graph keeps the user's layers ok")

# --- the data behind a layer input changed (edit, filter): the next run uses it, not the cache ---
from qnodes.ui.dock import PROJECT_SCOPE

edits = QgsVectorLayer("Point?crs=EPSG:3857&field=r:double", "Edits", "memory")
efs = []
for i in range(3):
    f = QgsFeature(edits.fields())
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i * 100, 0)))
    f["r"] = 1.0
    efs.append(f)
edits.dataProvider().addFeatures(efs)
QgsProject.instance().addMapLayer(edits)
etab = dock.new_graph()
es = etab.scene
evid = next(n.id for n in es.graph.nodes.values() if n.type_id == "qnodes.viewer")
esrc = es.add_node(
    "qnodes.vector_input", QPointF(0, 0), {"layer": edits.id(), "ignore_sampling": True}
).node.id
eatt = es.add_node("qnodes.field_attribute", QPointF(0, 200), {"name": "r"}).node.id
ebuf = es.add_node("native:buffer", QPointF(300, 0)).node.id
es.graph.connect(esrc, "layer", ebuf, "INPUT")
es.graph.connect(eatt, "field", ebuf, "DISTANCE")
es.graph.connect(ebuf, "OUTPUT", evid, "layer")
es._rebuild()


def edit_result():
    shown = QgsProject.instance().mapLayer(dock.viewer_layers[(etab.id, evid)])
    return shown.featureCount(), max(f.geometry().area() for f in shown.getFeatures())


run_and_wait()
n1, a1 = edit_result()
edits.startEditing()
edits.changeAttributeValue(next(edits.getFeatures()).id(), edits.fields().indexOf("r"), 5.0)
edits.commitChanges()
run_and_wait()
assert edit_result()[1] > 20 * a1, ("an edited attribute was not picked up", a1, edit_result())
edits.setSubsetString('"r" < 2')
run_and_wait()
assert edit_result()[0] == 2, ("a layer filter was not picked up", edit_result())
edits.setSubsetString("")
print("changed layer data re-runs ok")

# --- reopening the project: saved preview layers belong to their Viewers again (no second copy);
# a copy the user made of a preview (Layers panel > Duplicate Layer) is theirs and stays ---
old_preview = QgsProject.instance().mapLayer(dock.viewer_layers[(etab.id, evid)])
old_preview_id = old_preview.id()
kept_copy = old_preview.clone()
kept_copy.setName("My kept copy")
QgsProject.instance().addMapLayer(kept_copy)
kept_copy_id = kept_copy.id()
layer_count = len(QgsProject.instance().mapLayers())
dock.write_to_project()
dock.read_from_project()
pump()
assert dock.viewer_layers[(etab.id, evid)] == old_preview_id, dock.viewer_layers.get((etab.id, evid))
dock.activate(next(i for i, t in enumerate(dock.tabs) if t.id == etab.id))
run_and_wait()
assert QgsProject.instance().mapLayer(old_preview_id) is None, "the old preview was not replaced"
assert QgsProject.instance().mapLayer(kept_copy_id) is not None, "the user's copy of a preview was removed"
assert len(QgsProject.instance().mapLayers()) == layer_count, [
    lyr.name() for lyr in QgsProject.instance().mapLayers().values()
]
QgsProject.instance().removeMapLayer(kept_copy_id)
print("previews after reopening ok")

# --- a graph this QNodes cannot read (newer QNodes, damaged) stays in the project when saved, in
# its place; the graph that was active is active again (the saved index counts every graph) ---
if len(dock.tabs) < 2:
    dock.new_graph()
dock.write_to_project()
saved = json.loads(QgsProject.instance().readEntry(PROJECT_SCOPE, "graphs", "")[0])
readable = saved["graphs"]
newer = {"format": "qnodes-graph", "version": 99, "nodes": [], "links": [], "new_stuff": [1, 2]}
broken = {"id": "broken1", "name": "Broken", "graph": {"format": "qnodes-graph", "nodes": "x"}}
newer_a = {"id": "newer1", "name": "From a newer QNodes", "graph": newer}
newer_b = {"id": "newer2", "name": "Newer too", "graph": dict(newer, version=98)}
mixed = dict(saved, graphs=[broken, readable[0], newer_a, newer_b, *readable[1:]])
mixed["active"] = 4  # readable[1], after three graphs that are not opened
QgsProject.instance().writeEntry(PROJECT_SCOPE, "graphs", json.dumps(mixed))
dock.read_from_project()
pump()
assert [t.name for t in dock.tabs] == [g["name"] for g in readable], [t.name for t in dock.tabs]
assert dock.active is dock.tabs[1], (dock.active.name, readable[1]["name"])
dock.write_to_project()
again = json.loads(QgsProject.instance().readEntry(PROJECT_SCOPE, "graphs", "")[0])
order = [g["name"] for g in again["graphs"]]
assert [g["id"] for g in again["graphs"]] == [g["id"] for g in mixed["graphs"]], order
assert again["active"] == 4, again["active"]
assert next(g["graph"] for g in again["graphs"] if g["id"] == "newer1") == newer
# a graph opened after them and a deleted neighbour: the unreadable ones stay, none is lost
dock.delete_graph(0, confirm=False)
dock.write_to_project()
again = json.loads(QgsProject.instance().readEntry(PROJECT_SCOPE, "graphs", "")[0])["graphs"]
assert {"broken1", "newer1", "newer2"} <= {g["id"] for g in again}, [g["name"] for g in again]
QgsProject.instance().writeEntry(PROJECT_SCOPE, "graphs", json.dumps(saved))  # tidy up for what follows
dock.read_from_project()
pump()
print("unreadable graphs kept ok")

# --- Export says what to do with a point cloud, instead of a bare TypeError ---
from qgis.core import QgsPointCloudLayer

from qnodes.qgis_nodes import io_nodes

assert "Save As" in io_nodes._cannot_export(QgsPointCloudLayer())
print("point cloud export message ok")

dock.shutdown()
QgsProject.instance().clear()

pump()
app.exitQgis()
print("OK")
