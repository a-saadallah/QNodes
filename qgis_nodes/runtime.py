"""Thread-safe layer handling for runs in a background QgsTask.

QGIS objects belong to the thread that created them, and the project's layers
belong to the main thread. A run therefore never touches project layers or the
project itself from the worker thread:

1. Main thread, before the run (`prepare_resources`): a private copy is made of
   every project layer the graph reads, plus a copy of the project's transform
   context. The copies are released from the main thread (no thread affinity).
2. Worker thread (`adopt`): copies and cached results are pulled into the
   worker when a node uses them. Qt allows pulling objects that have no thread.
3. Worker thread, after the run (`release`): every layer in the cache and the
   results is released again, so the next run (another worker thread) can
   adopt it; viewer copies are pushed to the main thread for display.
"""

from __future__ import annotations

import functools
import os
from typing import Any

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeatureRequest,
    QgsMapLayer,
    QgsPointCloudLayer,
    QgsProcessingContext,
    QgsProject,
    QgsProviderRegistry,
    QgsRasterLayer,
    QgsVectorLayer,
)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QCoreApplication, QThread

from ..core.engine import SOURCE_STATE_KEY
from ..core.registry import NodeContext
from . import mainthread

LAYER_KEY = "layers"
INDEXING_KEY = "indexing"  # point clouds QGIS was still indexing when the run started
TRANSFORM_KEY = "transform_context"
ELLIPSOID_KEY = "ellipsoid"
PROJECT_CRS_KEY = "project_crs"  # Processing falls back to it ("ProjectCrs", extents without a CRS)
DISCARD_KEY = "discard"  # layers made during a run that are no longer needed: freed after the run
INPUT_TYPES = {"qnodes.vector_input", "qnodes.raster_input", "qnodes.pointcloud_input"}


# ---- main thread -------------------------------------------------------------


def copy_layer(layer: QgsMapLayer) -> QgsMapLayer | None:
    """An independent copy that can be handed to another thread."""
    if isinstance(layer, QgsVectorLayer) and layer.providerType() == "memory":
        # Memory layers cannot be re-opened from their source: copy features.
        copy = layer.materialize(QgsFeatureRequest())
        copy.setName(layer.name())
        return copy
    if isinstance(layer, QgsVectorLayer):
        copy = QgsVectorLayer(layer.source(), layer.name(), layer.providerType())
        copy.setSubsetString(layer.subsetString())
    elif isinstance(layer, QgsRasterLayer):
        copy = QgsRasterLayer(layer.source(), layer.name(), layer.providerType())
    elif isinstance(layer, QgsPointCloudLayer):
        copy = open_pointcloud(layer.source(), layer.name(), layer.providerType())
    else:
        return None
    return copy if copy.isValid() else None


def open_pointcloud(path: str, name: str, provider: str = "pdal") -> QgsPointCloudLayer:
    """A point cloud layer that never starts QGIS's indexing (writing <name>.copc.laz).

    An index that exists is used. Two indexings of one file at the same time (the user's
    layer and a copy for a run) crash QGIS; runs read the file itself anyway."""
    options = QgsPointCloudLayer.LayerOptions()
    try:
        options.skipIndexGeneration = True
    except AttributeError:  # older QGIS 3 versions: they do not index on load either
        pass
    return QgsPointCloudLayer(path, name, provider, options)


def pointcloud_on_main(
    path: str, name: str, provider: str = "pdal", ctx: NodeContext | None = None, renderer=None
) -> QgsPointCloudLayer:
    """A point cloud layer made and kept on the main thread, that never starts QGIS's indexing.

    Point cloud layers start work of their own (indexing, loading the index); made in a
    run's thread and moved, they crash QGIS later. Runs only read their file.

    QGIS indexes a LAS/LAZ file in the background after opening it (writing <name>.copc.laz).
    Removing the layer during that (a re-run, closing the graph) crashes QGIS, and so do two
    indexings of one file at once (a result and its Viewer copy). So no layer made here
    indexes: an index that exists is used, COPC files open with the "copc" provider and
    virtual point clouds with "vpc" ("pdal" would index them), and the Viewer turns other
    files into COPC itself (io_nodes.display_source)."""
    if provider == "pdal" and path.lower().endswith(".copc.laz"):
        provider = "copc"
    elif provider == "pdal" and path.lower().endswith(".vpc"):
        provider = "vpc"

    def make() -> QgsPointCloudLayer:
        layer = open_pointcloud(path, name, provider)
        if renderer is not None and layer.isValid():
            layer.setRenderer(renderer.clone())
        return layer

    return mainthread.call(make, ctx.feedback if ctx is not None else None)


def still_indexing(layer: QgsMapLayer) -> bool:
    """True while QGIS writes the index of a point cloud (LAS/LAZ files, after adding them)."""
    if not isinstance(layer, QgsPointCloudLayer) or layer.dataProvider() is None:
        return False
    try:
        state = layer.dataProvider().indexingState()
    except AttributeError:
        return False
    return int(getattr(state, "value", state)) == 1  # NotIndexed 0, Indexing 1, Indexed 2


# ---- has a project layer's data changed since the last run? ------------------------------------
# A layer input's cache key holds its layer's state (SOURCE_STATE_KEY): edits, filter and file.

_VERSION_PROP = "qnodes_data_version"  # on the layer object: counts its data changes
_TRACKED_PROP = "qnodes_tracked"


def _bump(layer_id: str, *_args) -> None:
    layer = QgsProject.instance().mapLayer(layer_id)
    if layer is not None:
        layer.setProperty(_VERSION_PROP, int(layer.property(_VERSION_PROP) or 0) + 1)


def _track(layer: QgsMapLayer) -> None:
    """Count the layer's data changes from now on: saved edits, a new filter, a new source."""
    if layer.property(_TRACKED_PROP):
        return
    layer.setProperty(_TRACKED_PROP, True)
    bump = functools.partial(_bump, layer.id())
    names = ["dataChanged", "dataSourceChanged"]
    if isinstance(layer, QgsVectorLayer):
        names += ["subsetStringChanged", "afterCommitChanges", "afterRollBack", "layerModified"]
    for name in names:
        signal = getattr(layer, name, None)
        if signal is not None:
            signal.connect(bump)


def _file_state(path: str) -> list:
    """Modification time and size of a layer's file (and a GeoPackage's write-ahead log): other
    programs can change the file too."""
    out = []
    for p in (path, path + "-wal") if path else ():
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append([st.st_mtime_ns, st.st_size])
    return out


def _layer_path(layer: QgsMapLayer) -> str:
    try:
        parts = QgsProviderRegistry.instance().decodeUri(layer.providerType(), layer.source())
    except Exception:  # noqa: BLE001 (a provider without decodeUri)
        return ""
    path = parts.get("path") if isinstance(parts, dict) else None
    return path if isinstance(path, str) else ""


def layer_state(layer: QgsMapLayer | None, ref: str = "") -> list | None:
    """What a layer input's result depends on besides the node's settings (main thread)."""
    if layer is None:
        if ref and os.path.isfile(ref.split("|")[0]):  # a file dropped from the Browser
            return ["file", _file_state(ref.split("|")[0])]
        return ["missing", ref]
    _track(layer)
    subset = layer.subsetString() if isinstance(layer, QgsVectorLayer) else ""
    return [
        sip.unwrapinstance(layer),  # the same layer object (not one removed and added again)
        int(layer.property(_VERSION_PROP) or 0),
        subset,
        _file_state(_layer_path(layer)),
    ]


def prepare_resources(graph, node_ids=None) -> dict[str, Any]:
    """Call in the main thread right before starting a run.
    Only layers read by `node_ids` (default: every node) are copied."""
    project = QgsProject.instance()
    layers: dict[str, QgsMapLayer] = {}
    indexing: dict[str, str] = {}
    states: dict[str, Any] = {}
    wanted = set(graph.nodes) if node_ids is None else set(node_ids)
    for nid, node in graph.nodes.items():
        if nid not in wanted or node.type_id not in INPUT_TYPES:
            continue
        ref = node.values.get("layer")
        if isinstance(ref, str):
            states[nid] = layer_state(project.mapLayer(ref), ref)
        if isinstance(ref, str) and ref not in layers:
            layer = project.mapLayer(ref)
            if still_indexing(layer):
                indexing[ref] = layer.name()  # the input node says so: run again when it is done
            elif layer is not None:
                copy = copy_layer(layer)
                if copy is not None:
                    if not isinstance(copy, QgsPointCloudLayer):
                        # Point clouds stay in the main thread: their helper objects (index
                        # loading, statistics) do not move with them, and freeing such a
                        # moved layer crashes QGIS. Runs only read their file name.
                        copy.moveToThread(None)
                    layers[ref] = copy
    return {
        LAYER_KEY: layers,
        INDEXING_KEY: indexing,
        SOURCE_STATE_KEY: states,
        TRANSFORM_KEY: project.transformContext(),
        ELLIPSOID_KEY: project.ellipsoid(),
        PROJECT_CRS_KEY: QgsCoordinateReferenceSystem(project.crs()),
    }


# ---- worker thread ---------------------------------------------------------------


def layers_in_value(value: Any):
    """Layers in a value: a layer, or a list of them (multi-inputs, multi-layer outputs)."""
    if isinstance(value, QgsMapLayer):
        yield value
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from layers_in_value(v)


def adopt(value: Any) -> Any:
    """Pull released layers into the current thread (no-op for other values)."""
    for layer in layers_in_value(value):
        if layer.thread() is None:  # no thread affinity
            layer.moveToThread(QThread.currentThread())
    return value


def let_go(value: Any) -> Any:
    """Release the layers in a value that the current thread owns (so another thread can adopt them)."""
    me = QThread.currentThread()
    for layer in layers_in_value(value):
        if layer.thread() == me:
            layer.moveToThread(None)
    return value


def project_layer(ctx: NodeContext, ref: str) -> QgsMapLayer | None:
    layer = ctx.resources.get(LAYER_KEY, {}).get(ref)
    return adopt(layer) if layer is not None else None


def discard_later(ctx: NodeContext, layer: QgsMapLayer) -> None:
    """A layer the run no longer needs. It is kept until the run is over and then
    freed by the main thread (`free_resources`), never in the middle of a run."""
    ctx.resources.setdefault(DISCARD_KEY, []).append(layer)


def make_context(ctx: NodeContext | None, with_project: bool = False) -> QgsProcessingContext:
    """A processing context. It only gets the project (which lives in the main thread)
    when `with_project` is set, and that is only done for calls made on the main thread."""
    context = QgsProcessingContext()
    if with_project:
        context.setProject(QgsProject.instance())
    if ctx is not None:
        tc = ctx.resources.get(TRANSFORM_KEY)
        if tc is not None:
            context.setTransformContext(tc)
        ellipsoid = ctx.resources.get(ELLIPSOID_KEY)
        if ellipsoid:
            context.setEllipsoid(ellipsoid)
    return context


def _layers_in(outputs: dict[str, Any]):
    for v in outputs.values():
        yield from layers_in_value(v)


def release(engine, results: dict, resources: dict | None = None) -> None:
    """End of a run, in the worker: give up every layer this thread owns."""
    me = QThread.currentThread()
    outputs_list = [outs for outs, _ in engine.cache.entries()]
    outputs_list += [r.outputs for r in results.values()]
    if resources:
        outputs_list.append(resources.get(LAYER_KEY, {}))
        outputs_list.append({DISCARD_KEY: resources.get(DISCARD_KEY, [])})
    seen: set[int] = set()
    for outputs in outputs_list:
        for layer in _layers_in(outputs):
            if id(layer) not in seen and layer.thread() == me:
                seen.add(id(layer))
                layer.moveToThread(None)


def reclaim(layers) -> None:
    """Main thread: take back released layers before they are deleted.

    A layer must be destroyed by the thread it belongs to; one with no thread
    at all would be destroyed in an undefined state.
    """
    main = QCoreApplication.instance().thread()
    for layer in layers:
        if isinstance(layer, QgsMapLayer) and layer.thread() is None:
            layer.moveToThread(main)


def free_resources(resources: dict) -> None:
    """Main thread, after a run: take back the run's layer copies and discarded
    layers, then let them go (they are destroyed in the main thread)."""
    reclaim(resources.get(LAYER_KEY, {}).values())
    reclaim(resources.get(DISCARD_KEY, []))
    resources.clear()


def dispose(engine) -> None:
    """Main thread: empty the result cache safely (plugin unload, project change)."""
    for outputs, _ in engine.cache.entries():
        reclaim(_layers_in(outputs))
    engine.cache.clear()
    engine.failures.clear()


def hand_to_main_thread(layer: QgsMapLayer) -> None:
    """In the worker: push a layer the main thread will display."""
    adopt(layer)
    if layer.thread() == QThread.currentThread():
        layer.moveToThread(QCoreApplication.instance().thread())
