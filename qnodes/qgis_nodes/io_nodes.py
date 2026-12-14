"""Layer input nodes (where sampling happens), viewer and export nodes."""

from __future__ import annotations

import math
from typing import Any

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeatureRequest,
    QgsPointCloudLayer,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)

from .. import compat
from ..core.registry import NodeContext, NodeRegistry, NodeType, RunPolicy
from ..core.sampling import SamplingMode, SamplingSettings, keep_feature, resolve_region
from ..core.sockets import SocketDef, SocketType

T = SocketType
VIEWER_TYPE_ID = "qnodes.viewer"


# ---- helpers ---------------------------------------------------------------


def _resolve_layer(ref: Any, cls):
    """A layer object, a layer id from the current project, or a file path."""
    if isinstance(ref, cls):
        return ref
    if isinstance(ref, str) and ref:
        layer = QgsProject.instance().mapLayer(ref)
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


def _region_in_layer_crs(settings: SamplingSettings, layer) -> QgsRectangle:
    extent = layer.extent()
    if settings.region is None:
        r = resolve_region(
            settings, (extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum())
        )
        return QgsRectangle(*r)
    rect = QgsRectangle(*settings.region)
    if settings.region_crs and settings.region_crs != layer.crs().authid():
        tr = QgsCoordinateTransform(
            QgsCoordinateReferenceSystem(settings.region_crs), layer.crs(), QgsProject.instance()
        )
        rect = tr.transformBoundingBox(rect)
    return rect


def _run(alg_id: str, params: dict, ctx: NodeContext) -> dict:
    import processing
    from qgis.core import QgsProcessingFeedback

    return processing.run(alg_id, params, feedback=ctx.feedback or QgsProcessingFeedback())


def _tag(layer, settings: SamplingSettings, base: str):
    label = settings.label()
    layer.setName(f"{base} [{label}]" if label else base)
    return layer


# ---- sampling per data type -------------------------------------------------


def sample_vector(layer: QgsVectorLayer, s: SamplingSettings, ctx: NodeContext) -> QgsVectorLayer:
    if s.is_full:
        return layer  # never modified: every downstream node writes new layers
    req = QgsFeatureRequest()
    if s.mode in (SamplingMode.REGION, SamplingMode.LOW_RES):
        req.setFilterRect(_region_in_layer_crs(s, layer))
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
        r = _region_in_layer_crs(s, layer)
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
        r = _region_in_layer_crs(s, layer)
        extent = f"{r.xMinimum()},{r.xMaximum()},{r.yMinimum()},{r.yMaximum()} [{layer.crs().authid()}]"
        out = _run(
            "pdal:filter", {"INPUT": layer, "FILTER_EXTENT": extent, "OUTPUT": "TEMPORARY_OUTPUT"}, ctx
        )
    return _tag(QgsPointCloudLayer(out["OUTPUT"], layer.name(), "pdal"), s, layer.name())


# ---- node types ---------------------------------------------------------------


def _input_node(type_id: str, label: str, stype: SocketType, cls, sampler) -> NodeType:
    def compute(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
        layer = _resolve_layer(inp["layer"], cls)
        if inp.get("ignore_sampling"):
            return {"layer": layer}
        return {"layer": sampler(layer, ctx.sampling, ctx)}

    return NodeType(
        id=type_id,
        label=label,
        category="Input / Layers",
        inputs=[
            SocketDef("layer", T.STRING, label="Layer", meta={"widget": "layer", "layer_type": stype.value}),
            SocketDef("ignore_sampling", T.BOOL, label="Always use full data", default=False),
        ],
        outputs=[SocketDef("layer", stype)],
        compute=compute,
        is_source=True,
    )


def _export(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    if ctx.is_preview:
        raise RuntimeError("Export only runs with 'Run full', so preview data is never written to disk.")
    layer, path = inp["layer"], inp["path"]
    if isinstance(layer, QgsRasterLayer):
        _run("gdal:translate", {"INPUT": layer, "OUTPUT": path}, ctx)
    elif isinstance(layer, QgsVectorLayer):
        _run("native:savefeatures", {"INPUT": layer, "OUTPUT": path}, ctx)
    else:
        raise TypeError(f"cannot export {type(layer).__name__}")
    return {"path": path}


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
    # The viewer only passes its input through; the dock (main thread) shows
    # the result as a temporary layer in the "QNodes Preview" group.
    registry.register(
        NodeType(
            id=VIEWER_TYPE_ID,
            label="Viewer",
            category="Output",
            inputs=[SocketDef("layer", T.ANY)],
            outputs=[],
            compute=lambda ctx, inp: {"layer": inp["layer"]},
        )
    )
    registry.register(
        NodeType(
            id="qnodes.export",
            label="Export",
            category="Output",
            inputs=[SocketDef("layer", T.ANY), SocketDef("path", T.FILE, meta={"widget": "save_file"})],
            outputs=[SocketDef("path", T.FILE)],
            compute=_export,
            default_policy=RunPolicy.MANUAL,
        )
    )
