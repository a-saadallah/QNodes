"""Layer input nodes (where sampling happens), viewer and export nodes."""

from __future__ import annotations

import math
import os
import shutil
import tempfile
from typing import Any

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsFeatureRequest,
    QgsMapLayer,
    QgsPointCloudLayer,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)

from .. import compat
from ..core.registry import NodeContext, NodeRegistry, NodeType, RunPolicy
from ..core.sampling import SamplingMode, SamplingSettings, keep_feature, region_for_share, resolve_region
from ..core.sockets import SocketDef, SocketType
from . import runtime, styling

T = SocketType
VIEWER_TYPE_ID = "qnodes.viewer"
EXPORT_TYPE_ID = "qnodes.export"


# ---- helpers ---------------------------------------------------------------


def _resolve_layer(ref: Any, cls, ctx: NodeContext):
    """A layer object, a project layer id (via its thread-safe copy), or a file path."""
    if isinstance(ref, cls):
        return runtime.adopt(ref)
    if isinstance(ref, str) and ref:
        layer = runtime.project_layer(ctx, ref)
        if isinstance(layer, cls):
            return layer
        if cls is QgsVectorLayer:
            layer = QgsVectorLayer(ref, "input", "ogr")
        elif cls is QgsRasterLayer:
            layer = QgsRasterLayer(ref, "input")
        else:
            layer = QgsPointCloudLayer(ref, "input", "pdal")
        if layer.isValid():
            return layer
    raise ValueError(f"cannot open layer '{ref}'")


def _region_in_layer_crs(settings: SamplingSettings, layer, ctx: NodeContext) -> QgsRectangle:
    extent = layer.extent()
    if settings.region is None:
        r = resolve_region(
            settings, (extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum())
        )
        return QgsRectangle(*r)
    rect = QgsRectangle(*settings.region)
    if settings.region_crs and settings.region_crs != layer.crs().authid():
        tc = ctx.resources.get(runtime.TRANSFORM_KEY) or QgsCoordinateTransformContext()
        tr = QgsCoordinateTransform(QgsCoordinateReferenceSystem(settings.region_crs), layer.crs(), tc)
        rect = tr.transformBoundingBox(rect)
    return rect


def _vector_region(layer: QgsVectorLayer, settings: SamplingSettings, ctx: NodeContext) -> QgsRectangle:
    """The preview region of a vector layer: the drawn region, else a box around the
    middle that holds the chosen share of the features (not of the area)."""
    if settings.region is not None:
        return _region_in_layer_crs(settings, layer, ctx)
    req = QgsFeatureRequest().setNoAttributes()
    centres = []
    for f in layer.getFeatures(req):
        if ctx.is_canceled():
            break
        g = f.geometry()
        if g is not None and not g.isEmpty():
            c = g.boundingBox().center()
            centres.append((c.x(), c.y()))
    e = layer.extent()
    box = region_for_share(
        centres, (e.xMinimum(), e.yMinimum(), e.xMaximum(), e.yMaximum()), settings.fraction
    )
    return QgsRectangle(*box)


def _run(alg_id: str, params: dict, ctx: NodeContext) -> dict:
    import processing
    from qgis.core import QgsProcessingFeedback

    return processing.run(
        alg_id, params, context=runtime.make_context(ctx), feedback=ctx.feedback or QgsProcessingFeedback()
    )


def _tag(layer, settings: SamplingSettings, base: str):
    """Keep the source layer's name: expressions refer to layers by name (raster
    calculator: "dem@1"), so it must not change between preview and full runs.
    The preview label is stored on the layer and shown by the viewer."""
    layer.setName(base)
    layer.setCustomProperty("qnodes/sampling", settings.label())
    return layer


# ---- sampling per data type -------------------------------------------------


def sample_vector(layer: QgsVectorLayer, s: SamplingSettings, ctx: NodeContext) -> QgsVectorLayer:
    if s.is_full:
        return layer  # never modified: every downstream node writes new layers
    req = QgsFeatureRequest()
    if s.mode in (SamplingMode.REGION, SamplingMode.LOW_RES):
        req.setFilterRect(_vector_region(layer, s, ctx))
    elif s.mode == SamplingMode.RANDOM:
        ids_req = QgsFeatureRequest().setNoAttributes()
        ids_req.setFlags(compat.NO_GEOMETRY)
        fids = [f.id() for f in layer.getFeatures(ids_req) if keep_feature(f.id(), s.fraction, s.seed)]
        req.setFilterFids(fids)
    elif s.mode == SamplingMode.FIRST_N:
        req.setLimit(s.first_n)
    return _tag(layer.materialize(req), s, layer.name())


def sample_raster(layer: QgsRasterLayer, s: SamplingSettings, ctx: NodeContext):
    if s.is_full:
        return layer
    if s.mode == SamplingMode.LOW_RES:
        # Same extent, coarser pixels: pixel count shrinks by `fraction`.
        res = layer.rasterUnitsPerPixelX() / math.sqrt(s.fraction)
        out = _run(
            "gdal:warpreproject",
            {"INPUT": layer, "TARGET_RESOLUTION": res, "RESAMPLING": 1, "OUTPUT": "TEMPORARY_OUTPUT"},
            ctx,
        )
    else:  # REGION (RANDOM / FIRST_N make no sense for rasters: use a region)
        r = _region_in_layer_crs(s, layer, ctx)
        projwin = f"{r.xMinimum()},{r.xMaximum()},{r.yMinimum()},{r.yMaximum()} [{layer.crs().authid()}]"
        out = _run(
            "gdal:cliprasterbyextent", {"INPUT": layer, "PROJWIN": projwin, "OUTPUT": "TEMPORARY_OUTPUT"}, ctx
        )
    return _tag(QgsRasterLayer(out["OUTPUT"], layer.name()), s, layer.name())


def sample_pointcloud(layer: QgsPointCloudLayer, s: SamplingSettings, ctx: NodeContext):
    if s.is_full:
        return layer
    if s.mode in (SamplingMode.RANDOM, SamplingMode.LOW_RES):
        out = _run(
            "pdal:thinbydecimate",
            {"INPUT": layer, "POINTS_NUMBER": max(1, round(1 / s.fraction)), "OUTPUT": "TEMPORARY_OUTPUT"},
            ctx,
        )
    else:
        r = _region_in_layer_crs(s, layer, ctx)
        extent = f"{r.xMinimum()},{r.xMaximum()},{r.yMinimum()},{r.yMaximum()} [{layer.crs().authid()}]"
        out = _run(
            "pdal:filter", {"INPUT": layer, "FILTER_EXTENT": extent, "OUTPUT": "TEMPORARY_OUTPUT"}, ctx
        )
    return _tag(QgsPointCloudLayer(out["OUTPUT"], layer.name(), "pdal"), s, layer.name())


def sample_outputs(ctx: NodeContext, node_type: NodeType, outputs: dict[str, Any]) -> dict[str, Any]:
    """Preview sample of what a node without inputs made (random points, grids, ...):
    the same sampling a layer input applies, so previews stay small however the data starts."""
    samplers = {T.VECTOR: (QgsVectorLayer, sample_vector), T.RASTER: (QgsRasterLayer, sample_raster)}
    samplers[T.POINTCLOUD] = (QgsPointCloudLayer, sample_pointcloud)

    def one(value: Any, stype: SocketType) -> Any:
        if isinstance(value, (list, tuple)):
            return [one(v, stype) for v in value]
        cls, sampler = samplers[stype]
        if isinstance(value, str) and value:
            try:
                value = _resolve_layer(value, cls, ctx)  # a result written to a file
            except ValueError:
                return value
        if not isinstance(value, cls):
            return value
        sample = sampler(runtime.adopt(value), ctx.sampling, ctx)
        if sample is not value:
            # Keep the full layer until the run is over; the main thread frees it then.
            # Freed here, in the middle of the run, the Viewer's copy of the sample
            # could later turn up deleted ("wrapped C/C++ object ... has been deleted").
            runtime.discard_later(ctx, value)
        return sample

    out = dict(outputs)
    for o in node_type.outputs:
        if o.type in samplers and out.get(o.name) is not None:
            out[o.name] = one(out[o.name], o.type)
    return out


# ---- node types ---------------------------------------------------------------


def _input_node(type_id: str, label: str, stype: SocketType, cls, sampler) -> NodeType:
    def compute(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
        layer = _resolve_layer(inp["layer"], cls, ctx)
        if inp.get("ignore_sampling"):
            return {"layer": layer}
        return {"layer": sampler(layer, ctx.sampling, ctx)}

    return NodeType(
        id=type_id,
        label=label,
        category="Input / Layers",
        inputs=[
            SocketDef(
                "layer",
                T.STRING,
                label="Layer",
                meta={"widget": "layer", "layer_type": stype.value, "no_socket": True},
            ),
            SocketDef("ignore_sampling", T.BOOL, label="Always use full data", default=False),
        ],
        outputs=[SocketDef("layer", stype)],
        compute=compute,
        is_source=True,
    )


_SHAPEFILE_PARTS = (".shp", ".shx", ".dbf", ".prj", ".cpg", ".qix", ".sbn", ".sbx", ".qmd", ".shp.xml")


def _plain_file(path: str) -> bool:
    """A file on disk (not a database URI, a layer inside a GeoPackage, or memory:)."""
    return (
        bool(path)
        and "|" not in path
        and "://" not in path
        and not path.lower().startswith(("memory:", "postgres:", "postgresql:", "ogr:", "dbname="))
    )


def _write(layer, path: str, ctx: NodeContext) -> str:
    if isinstance(layer, QgsRasterLayer):
        result = _run("gdal:translate", {"INPUT": layer, "OUTPUT": path}, ctx)
    elif isinstance(layer, QgsVectorLayer):
        result = _run("native:savefeatures", {"INPUT": layer, "OUTPUT": path}, ctx)
    else:
        raise TypeError(f"cannot export {type(layer).__name__}")
    out = result.get("OUTPUT") if isinstance(result, dict) else None
    return out if isinstance(out, str) and out else path


def _export(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    """Write the layer to its file without ever leaving a half-written one.

    The file is written into a temporary folder next to the destination and only
    moved into place when writing finished and the run was not stopped. A file
    already at the destination stays untouched until then.
    """
    if ctx.is_preview:
        raise RuntimeError("Export only runs with 'Run full', so preview data is never written to disk.")
    layer, path = inp["layer"], str(inp["path"] or "")
    if not isinstance(layer, (QgsRasterLayer, QgsVectorLayer)):
        raise TypeError(f"cannot export {type(layer).__name__}")
    if not _plain_file(path):
        written = _write(layer, path, ctx)  # databases write their own transactions
        return {"path": written}
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    stage = tempfile.mkdtemp(prefix=".qnodes-export-", dir=folder)
    try:
        written = _write(layer, os.path.join(stage, os.path.basename(path)), ctx)
        if inp.get("style", True) and not ctx.is_canceled():
            styling.write_style(layer, written)  # inside a GeoPackage, else a .qml beside the file
        if ctx.is_canceled():
            raise RuntimeError("canceled before the file was complete; the destination was not changed")
        final = os.path.join(folder, os.path.basename(written))
        if final.lower().endswith(".shp"):
            # Old index or sidecar files of a previous shapefile would not match the new one.
            stem = final[:-4]
            for ext in _SHAPEFILE_PARTS:
                if os.path.exists(stem + ext):
                    os.remove(stem + ext)
        try:
            for name in os.listdir(stage):
                os.replace(os.path.join(stage, name), os.path.join(folder, name))
        except PermissionError:
            raise RuntimeError(
                f"cannot replace {final}: it is open in QGIS or another program. Close it and run again."
            ) from None
        return {"path": final}
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _view(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    layer = inp["layer"]
    if isinstance(layer, str):
        for cls in (QgsVectorLayer, QgsRasterLayer, QgsPointCloudLayer):
            try:
                layer = _resolve_layer(layer, cls, ctx)
                break
            except ValueError:
                continue
    if isinstance(layer, QgsMapLayer):
        layer = runtime.adopt(layer)
        try:
            copy = styling.styled_copy(layer)  # keeps the style set by Style / Labels nodes
        except (RuntimeError, TypeError):
            copy = runtime.copy_layer(layer)
        if copy is not None:
            runtime.hand_to_main_thread(copy)
            return {"layer": copy}
    return {"layer": None}


def register(registry: NodeRegistry) -> None:
    registry.register(
        _input_node("qnodes.vector_input", "Vector Layer", T.VECTOR, QgsVectorLayer, sample_vector)
    )
    registry.register(
        _input_node("qnodes.raster_input", "Raster Layer", T.RASTER, QgsRasterLayer, sample_raster)
    )
    registry.register(
        _input_node(
            "qnodes.pointcloud_input",
            "Point Cloud Layer",
            T.POINTCLOUD,
            QgsPointCloudLayer,
            sample_pointcloud,
        )
    )
    # The viewer hands a fresh copy of its input to the main thread, where the
    # dock shows it in the "QNodes Preview" group. Never cached: the copy is
    # owned by the project once displayed. The dock tells the engine which
    # viewers are still up to date on the map, so those are not run again.
    registry.register(
        NodeType(
            id=VIEWER_TYPE_ID,
            label="Viewer",
            category="Output",
            inputs=[SocketDef("layer", T.ANY)],
            outputs=[],
            compute=_view,
            cache=False,
            is_output=True,
        )
    )
    registry.register(
        NodeType(
            id=EXPORT_TYPE_ID,
            label="Export",
            category="Output",
            inputs=[
                SocketDef("layer", T.ANY),
                SocketDef("path", T.FILE, meta={"widget": "save_file"}),
                # The look set by Style / Labels nodes: inside a GeoPackage, else a .qml beside the file.
                SocketDef("style", T.BOOL, label="Save style", default=True, meta={"advanced": True}),
            ],
            outputs=[SocketDef("path", T.FILE)],
            compute=_export,
            default_policy=RunPolicy.MANUAL,
            is_output=True,
            full_only=True,
        )
    )
