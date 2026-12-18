"""Python nodes in QGIS: where the files live, what ctx.run does, and reloading on save.

Folders: <QGIS profile>/qnodes/nodes (your own) and the "nodes" folder inside the team
library folder (set in the QNodes settings), so a team shares nodes like it shares groups.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsMapLayer,
    QgsMessageLog,
    QgsRectangle,
    QgsReferencedRectangle,
)
from qgis.PyQt.QtCore import QFileSystemWatcher, QObject, QTimer, pyqtSignal

from ..core import pynodes
from ..core.registry import NodeContext, NodeRegistry
from ..core.sockets import SocketType
from . import group_library, mainthread, runtime

T = SocketType
LOG_TAG = "QNodes"
TEAM_SUBFOLDER = "nodes"

TEMPLATE = '''"""My QNodes nodes. QNodes loads this file again as soon as you save it.

Help: QNodes help, section "Python nodes". Each @node function is a node in Add node.
"""

from qgis.core import QgsFeatureRequest

from qnodes.sdk import INTEGER, NUMBER, VECTOR, Input, Output, node


@node(
    "my.keep_largest",
    "Keep largest",
    category="My nodes",
    inputs=[Input("layer", VECTOR), Input("count", INTEGER, default=10, min=1)],
    outputs=[Output("layer", VECTOR)],
)
def keep_largest(ctx, layer, count):
    """The features with the largest area."""
    areas = sorted(((f.geometry().area(), f.id()) for f in layer.getFeatures()), reverse=True)
    keep = [fid for _, fid in areas[:count]]
    ctx.log(f"kept {len(keep)} of {len(areas)} features")
    return layer.materialize(QgsFeatureRequest().setFilterFids(keep))


@node(
    "my.buffer_dissolve",
    "Buffer and dissolve",
    category="My nodes",
    inputs=[Input("layer", VECTOR), Input("distance", NUMBER, default=10.0, min=0)],
    outputs=[Output("layer", VECTOR)],
)
def buffer_dissolve(ctx, layer, distance):
    """Processing algorithms inside a node: ctx.run(id, PARAMETER=value, ...)."""
    buffered = ctx.run("native:buffer", INPUT=layer, DISTANCE=distance)["OUTPUT"]
    return ctx.run("native:dissolve", INPUT=buffered)["OUTPUT"]
'''


def user_nodes_dir() -> Path:
    """<QGIS profile>/qnodes/nodes"""
    return Path(QgsApplication.qgisSettingsDirPath()) / "qnodes" / "nodes"


def team_nodes_dir() -> str:
    team = group_library.team_library_dir()
    return str(Path(team) / TEAM_SUBFOLDER) if team else ""


def folders() -> list[str]:
    return [p for p in (str(user_nodes_dir()), team_nodes_dir()) if p]


# ---- running ----------------------------------------------------------------------


def run_processing(registry: NodeRegistry):
    """ctx.run: a Processing algorithm, run like its node (temporary outputs come back as
    layers, main-thread algorithms are handed to the main thread)."""

    def run(ctx: NodeContext, algorithm_id: str, parameters: dict) -> dict:
        if algorithm_id not in registry:
            raise KeyError(f"no Processing algorithm '{algorithm_id}'")
        node_type = registry.get(algorithm_id)
        known = {s.name for s in node_type.inputs}
        unknown = sorted(set(parameters) - known)
        if unknown:
            raise KeyError(
                f"{algorithm_id} has no parameter {', '.join(unknown)} (it has {', '.join(sorted(known))})"
            )
        out = node_type.compute(ctx, dict(parameters))
        made = getattr(ctx, "sdk_layers", None)
        if made is not None:
            made += list(runtime.layers_in_value(list(out.values())))
        return out

    return run


def _numbers(text: str) -> list[float] | None:
    try:
        n = [float(p) for p in text.split(",")]
    except ValueError:
        return None
    return n if len(n) == 4 else None


def to_python(stype: SocketType, value: Any) -> Any:
    """Stored values as QGIS objects: CRS and extents (a layer gives its own)."""
    if stype == T.CRS:
        if isinstance(value, QgsMapLayer):
            return value.crs()
        if isinstance(value, str) and value:
            return QgsCoordinateReferenceSystem(value)
    if stype == T.EXTENT:
        if isinstance(value, QgsMapLayer):
            return QgsReferencedRectangle(value.extent(), value.crs())
        if isinstance(value, str) and value:
            text, _, crs = value.partition("[")
            n = _numbers(text.strip())
            if n is not None:  # xmin,xmax,ymin,ymax
                rect = QgsRectangle(n[0], n[2], n[1], n[3])
                crs_obj = QgsCoordinateReferenceSystem(crs.rstrip("] ").strip()) if crs else None
                return QgsReferencedRectangle(rect, crs_obj) if crs_obj and crs_obj.isValid() else rect
    if isinstance(value, str) and type(value) is not str:
        return str(value)  # field nodes' expression text
    return value


def wrap(spec, compute):
    """The QGIS side of every Python node: values as QGIS objects, the main thread on request."""
    types = {i.name: SocketType(i.type) for i in spec.inputs}

    def call(ctx: NodeContext, values: dict[str, Any]) -> dict[str, Any]:
        ctx.sdk_layers = []  # layers made by ctx.run in this node
        try:
            return run(ctx, values)
        finally:
            kept = {id(x) for x in runtime.layers_in_value(list(values.values()))}
            for layer in ctx.sdk_layers:
                if id(layer) not in kept:
                    # Not returned: freed after the run, on the main thread. Deleting a
                    # Processing result in the middle of a run can crash QGIS 3.
                    runtime.discard_later(ctx, layer)
            ctx.sdk_layers = None

    def run(ctx: NodeContext, values: dict[str, Any]) -> dict[str, Any]:
        values = {k: to_python(types.get(k, T.ANY), v) for k, v in values.items()}
        if not spec.main_thread or mainthread.on_main_thread():
            return keep(ctx, compute(ctx, values))
        layers = list(values.values())
        runtime.let_go(layers)

        def on_main() -> dict[str, Any]:
            runtime.adopt(layers)
            try:
                return runtime.let_go(compute(ctx, values))
            finally:
                runtime.let_go(layers)

        try:
            out = mainthread.call(on_main, ctx.feedback)
        finally:
            runtime.adopt(layers)
        return keep(ctx, {k: runtime.adopt(v) for k, v in out.items()})

    def keep(ctx: NodeContext, out: dict[str, Any]) -> dict[str, Any]:
        returned = {id(x) for x in runtime.layers_in_value(list(out.values()))}
        ctx.sdk_layers = [x for x in ctx.sdk_layers if id(x) not in returned]
        return out

    return call


def load(registry: NodeRegistry) -> list[str]:
    """(Re)load the Python nodes of all folders into the registry. Returns the errors."""
    found, errors = pynodes.load_folders(folders(), run_processing(registry), wrap)
    pynodes.install(registry, found, errors)
    for e in errors:
        QgsMessageLog.logMessage(f"Python nodes: {e}", LOG_TAG)
    return errors


def new_file(name: str = "my_nodes") -> Path:
    """A new node file from the template in your folder (a free name)."""
    folder = user_nodes_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"\W+", "_", name).strip("_") or "my_nodes"
    path, n = folder / f"{stem}.py", 2
    while path.exists():
        path, n = folder / f"{stem}_{n}.py", n + 1
    text = TEMPLATE
    if n > 2:  # node ids must be unique: the second file gets its own
        text = text.replace('"my.', f'"my{n - 1}.').replace(
            'category="My nodes"', f'category="My nodes {n - 1}"'
        )
    path.write_text(text, encoding="utf-8")
    return path


class Watcher(QObject):
    """Reloads the Python nodes when a node file is saved, added or removed."""

    reloaded = pyqtSignal(list)  # errors

    def __init__(self, registry: NodeRegistry, parent=None) -> None:
        super().__init__(parent)
        self.registry = registry
        self._fs = QFileSystemWatcher(self)
        self._fs.fileChanged.connect(self._later)
        self._fs.directoryChanged.connect(self._later)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(400)  # editors save in several steps
        self._timer.timeout.connect(self._check)
        self._snapshot = self._state()
        self.watch()

    def _state(self) -> dict[str, float]:
        out = {}
        for folder in folders():
            for p in pynodes.node_files(folder):
                try:
                    out[str(p)] = p.stat().st_mtime
                except OSError:
                    pass
        return out

    def watch(self) -> None:
        old = self._fs.files() + self._fs.directories()
        if old:
            self._fs.removePaths(old)
        paths = [f for f in folders() if Path(f).is_dir()] + list(self._state())
        if paths:
            self._fs.addPaths(paths)

    def _later(self, *_args) -> None:
        self._timer.start()

    def _check(self) -> None:
        if self._state() != self._snapshot:
            self.reload()
        else:
            self.watch()  # a file replaced by the same content: keep watching it

    def reload(self) -> list[str]:
        """Load the folders again (also when nothing changed: the menu's Reload)."""
        errors = load(self.registry)
        self._snapshot = self._state()
        self.watch()  # a file saved by renaming is a new file to watch
        self.reloaded.emit(errors)
        return errors

    def stop(self) -> None:
        self._timer.stop()
        old = self._fs.files() + self._fs.directories()
        if old:
            self._fs.removePaths(old)
