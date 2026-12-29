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
from . import export_settings, mainthread, runtime, styling

T = SocketType
VIEWER_TYPE_ID = "qnodes.viewer"
EXPORT_TYPE_ID = "qnodes.export"


# ---- helpers ---------------------------------------------------------------


def _resolve_layer(ref: Any, cls, ctx: NodeContext):
    """A layer object, a project layer id (via its thread-safe copy), or a file path."""
    if isinstance(ref, cls):
        return runtime.adopt(ref)
    if isinstance(ref, str) and ref:
        indexing = ctx.resources.get(runtime.INDEXING_KEY, {})
        if ref in indexing:
            raise ValueError(
                f"QGIS is still indexing the point cloud '{indexing[ref]}' (progress in the status bar): "
                "run again when it has finished"
            )
        layer = runtime.project_layer(ctx, ref)
        if isinstance(layer, cls):
            return layer
        if cls is QgsVectorLayer:
            layer = QgsVectorLayer(ref, "input", "ogr")
        elif cls is QgsRasterLayer:
            layer = QgsRasterLayer(ref, "input")
        else:
            layer = mainthread.call(lambda: runtime.open_pointcloud(ref, "input"), ctx.feedback)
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
    """A preview sample of a point cloud: every n-th point, or the points in the region.

    Runs PDAL itself (a plain program, no QGIS objects in this thread) and makes the
    result layer on the main thread. QGIS's PDAL Processing tools would build point
    cloud layers in this background thread, which crashes QGIS 4 now and then."""
    if s.is_full:
        return layer
    name = layer.name()
    if s.mode in (SamplingMode.RANDOM, SamplingMode.LOW_RES):
        step = max(1, round(1 / s.fraction))
        stage = {"type": "filters.decimation", "step": step}
        alg, params = "pdal:thinbydecimate", {"POINTS_NUMBER": step}
    else:
        r = _region_in_layer_crs(s, layer, ctx)
        stage = {
            "type": "filters.crop",
            "bounds": f"([{r.xMinimum()}, {r.xMaximum()}], [{r.yMinimum()}, {r.yMaximum()}])",
        }
        # The region is already in the layer's CRS. pdal:filter takes a QGIS expression, which
        # QGIS translates for PDAL.
        x0, x1, y0, y1 = (f"{v:.10f}" for v in (r.xMinimum(), r.xMaximum(), r.yMinimum(), r.yMaximum()))
        box = f"X >= {x0} AND X <= {x1} AND Y >= {y0} AND Y <= {y1}"  # fixed-point, never 1e-05
        alg, params = "pdal:filter", {"FILTER_EXPRESSION": box}
    path = _pdal_sample(layer.source(), (stage,), ctx)
    if path is None:  # no pdal program: QGIS's own tool, on the main thread
        path = _processing_copc(alg, {"INPUT": layer.source(), **params}, ctx)
    result = runtime.pointcloud_on_main(path, name, "pdal", ctx)
    if not result.isValid():
        raise ValueError(f"the preview sample of '{name}' could not be opened: {path}")
    return mainthread.call(lambda: _tag(result, s, name), ctx.feedback)


def _pdal_sample(source: str, stages: tuple, ctx: NodeContext, copc_only: bool = False) -> str | None:
    """Run PDAL stages on a point cloud file; the result file (COPC when this PDAL writes it), or
    None without PDAL (or, with `copc_only`, without COPC writing)."""
    from ..core import pdalpipe
    from . import pdal_nodes

    if not source or not os.path.isfile(source):
        return None  # not a local file (a URL, EPT service, ...): QGIS's tool reads those
    try:
        exe = pdal_nodes.find_pdal(ctx.config or {})
    except Exception:  # noqa: BLE001 (no PDAL program: fall back)
        return None
    if pdal_nodes.has_stage(exe, "writers.copc"):
        path = pdalpipe._out_path(ctx, "copc.laz")
        writer = pdalpipe.stage("writers.copc", filename=path)
    elif copc_only:
        return None
    else:
        path = pdalpipe._out_path(ctx, "laz")
        writer = pdalpipe.stage("writers.las", filename=path, compression="laszip", forward="all")
    host = pdalpipe.PdalHost(find_pdal=lambda ctx_: exe)
    pdalpipe._finish(path, pdalpipe.Pipeline(source, tuple(stages)), writer, ctx, host)
    return path


def _processing_copc(alg: str, params: dict, ctx: NodeContext) -> str:
    """Run one of QGIS's PDAL tools on the main thread, writing COPC; returns the result file.
    (Made in a run's thread, their point cloud layers crash QGIS 4 now and then.)"""
    from ..core import pdalpipe

    os.makedirs(ctx.temp_dir, exist_ok=True)
    out = pdalpipe._out_path(ctx, "copc.laz")
    mainthread.call(lambda: _run(alg, {**params, "OUTPUT": out}, ctx), ctx.feedback)
    if not os.path.isfile(out):
        raise ValueError(f"QGIS's {alg} wrote no point cloud: no points are left, or it failed (see the log)")
    return out


def needs_indexing(layer: QgsPointCloudLayer) -> bool:
    """Would QGIS have to index this point cloud to show it? A local file read by the "pdal"
    provider (LAS, LAZ, ...) that is not COPC and has no index (<name>.copc.laz) next to it."""
    source = layer.source()
    if layer.providerType() != "pdal" or not os.path.isfile(source):
        return False
    if source.lower().endswith(".copc.laz"):
        return False
    return not os.path.isfile(os.path.splitext(source)[0] + ".copc.laz")


def display_source(layer: QgsPointCloudLayer, ctx: NodeContext) -> tuple[str, str]:
    """The file and provider a Viewer shows a point cloud with. A file QGIS would have to index
    is turned into COPC here, in the run (with progress, stopped by Stop): QGIS's own indexing
    runs in the background after the layer is shown, and removing the layer before it is done
    (a re-run, closing the graph) crashes QGIS."""
    if not needs_indexing(layer):
        return layer.source(), layer.providerType()
    path = _pdal_sample(layer.source(), (), ctx, copc_only=True)
    if path is None:  # no PDAL program, or one without COPC writing: QGIS's own tool
        path = _processing_copc("pdal:convertformat", {"INPUT": layer.source()}, ctx)
    return path, "copc"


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


# ---- export formats ----------------------------------------------------------------------


class ExportFormat:
    def __init__(self, name: str, extension: str, kind: str, driver: str, options: dict | None = None):
        self.name, self.extension, self.kind, self.driver = name, extension, kind, driver
        self.options = options or {}  # extra Processing parameters for the writer

    @property
    def choice(self) -> str:
        return f"{self.name} ({self.extension})"

    @property
    def file_filter(self) -> str:
        return f"{self.name} (*{self.extension})"


AUTOMATIC = "Automatic (from the file name)"
STAGE_NAME = "export"  # file name used while writing, before the file is moved into place
_ALL_FORMATS = [
    ExportFormat("GeoPackage", ".gpkg", "vector", "GPKG"),
    ExportFormat("Shapefile", ".shp", "vector", "ESRI Shapefile"),
    ExportFormat("GeoJSON", ".geojson", "vector", "GeoJSON"),
    ExportFormat("FlatGeobuf", ".fgb", "vector", "FlatGeobuf"),
    ExportFormat("GeoParquet", ".parquet", "vector", "Parquet"),
    ExportFormat("CSV, geometry as WKT", ".csv", "vector", "CSV", {"LAYER_OPTIONS": "GEOMETRY=AS_WKT"}),
    ExportFormat("KML", ".kml", "vector", "KML"),
    ExportFormat("DXF", ".dxf", "vector", "DXF"),
    ExportFormat("GeoTIFF", ".tif", "raster", "GTiff"),
    ExportFormat("Cloud-optimized GeoTIFF", ".tif", "raster", "COG"),
    ExportFormat("ERDAS Imagine", ".img", "raster", "HFA"),
]
DEFAULT_EXTENSION = {"vector": ".gpkg", "raster": ".tif"}  # Automatic, file name without an ending


def _driver_available(fmt: ExportFormat) -> bool:
    try:
        from osgeo import gdal, ogr
    except ImportError:  # pragma: no cover
        return True
    lookup = ogr.GetDriverByName if fmt.kind == "vector" else gdal.GetDriverByName
    return lookup(fmt.driver) is not None


EXPORT_FORMATS = [f for f in _ALL_FORMATS if _driver_available(f)]


def export_format(choice: Any) -> ExportFormat | None:
    """The format for a Format choice (None: automatic)."""
    return next((f for f in EXPORT_FORMATS if choice in (f.choice, f.name)), None)


def _kind(layer) -> str:
    return "raster" if isinstance(layer, QgsRasterLayer) else "vector"


def _known_extension(ext: str, kind: str) -> bool:
    from qgis.core import QgsRasterFileWriter, QgsVectorFileWriter

    if not ext:
        return False
    if kind == "raster":
        return bool(QgsRasterFileWriter.driverForExtension(ext.lstrip(".")))
    return bool(QgsVectorFileWriter.driverForExtension(ext.lstrip(".")))


def export_target(path: str, choice: Any, layer) -> tuple[str, ExportFormat | None]:
    """The file to write and its format, from the Path and Format fields.

    Automatic: the file name's ending decides; without one, GeoPackage (vector)
    or GeoTIFF (raster). A chosen format replaces an ending GDAL knows
    (roads.shp -> roads.gpkg) and is added to any other name (roads -> roads.gpkg).
    """
    kind = _kind(layer)
    fmt = export_format(choice)
    stem, ext = os.path.splitext(path)
    if fmt is None:
        if not ext:
            return path + DEFAULT_EXTENSION[kind], None
        if not _known_extension(ext, kind):
            names = ", ".join(sorted({f.extension for f in EXPORT_FORMATS if f.kind == kind}))
            raise ValueError(
                f"'{ext}' is not a {kind} file type QGIS can write. Choose a Format on the node, "
                f"or end the file name with one of: {names}"
            )
        return path, None
    if fmt.kind != kind:
        raise ValueError(
            f"{fmt.name} is a {fmt.kind} format, but this is a {kind} layer. Choose another Format."
        )
    if ext.lower() == fmt.extension:
        return path, fmt
    if ext and (_known_extension(ext, "vector") or _known_extension(ext, "raster")):
        return stem + fmt.extension, fmt
    return path + fmt.extension, fmt


def _write_raster(layer: QgsRasterLayer, path: str, ctx: NodeContext, fmt: ExportFormat | None) -> str:
    """GDAL directly: it reports errors (Processing's gdal tools fail silently) and can be stopped."""
    from osgeo import gdal
    from qgis.core import QgsRasterFileWriter

    driver = fmt.driver if fmt is not None else ""
    driver = (
        driver or QgsRasterFileWriter.driverForExtension(os.path.splitext(path)[1].lstrip(".")) or "GTiff"
    )

    def progress(done, _message, _data):
        if ctx.feedback is not None:
            ctx.feedback.setProgress(100.0 * done)
        return 0 if ctx.is_canceled() else 1

    gdal.ErrorReset()
    ds = gdal.Translate(path, layer.source(), options=gdal.TranslateOptions(format=driver, callback=progress))
    if ds is None:
        if ctx.is_canceled():
            raise RuntimeError("canceled")
        reason = gdal.GetLastErrorMsg() or "unknown GDAL error"
        raise RuntimeError(f"could not write the raster ({driver}): {reason}")
    ds = None  # closes and finishes the file
    return path


def _cannot_export(value: Any) -> str:
    if isinstance(value, QgsPointCloudLayer):
        return (
            "Export writes vector and raster layers, not point clouds. To save a point cloud, link it to a "
            "Viewer, then right-click its layer in the Layers panel › Export › Save As…"
        )
    if value is None:
        return "nothing arrives at Layer: link a layer into the Export node"
    return f"Export writes vector and raster layers; it got {type(value).__name__}"


def _write(layer, path: str, ctx: NodeContext, fmt: ExportFormat | None = None, layer_name: str = "") -> str:
    options = dict(fmt.options) if fmt is not None else {}
    if isinstance(layer, QgsRasterLayer) and layer.providerType() == "gdal":
        return _write_raster(layer, path, ctx, fmt)
    if isinstance(layer, QgsRasterLayer):
        result = _run("gdal:translate", {"INPUT": layer, "OUTPUT": path, **options}, ctx)
    elif isinstance(layer, QgsVectorLayer):
        if layer_name:
            options["LAYER_NAME"] = layer_name  # the name inside e.g. a GeoPackage
        result = _run("native:savefeatures", {"INPUT": layer, "OUTPUT": path, **options}, ctx)
    else:
        raise ValueError(_cannot_export(layer))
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
        raise ValueError(_cannot_export(layer))
    settings = inp.get("settings") if isinstance(inp.get("settings"), dict) else None
    if settings:  # made in QGIS's "Save … as" dialog: they decide the format
        export_settings.check_kind(settings, layer)
        path, fmt = export_settings.target_path(path.strip(), settings), None
    elif not path.strip():
        raise ValueError("Choose where to save: click Path on the Export node")
    elif not _plain_file(path):
        written = _write(layer, path, ctx)  # databases write their own transactions
        return {"path": written}
    else:
        path, fmt = export_target(path, inp.get("format"), layer)
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    stage = tempfile.mkdtemp(prefix=".qnodes-export-", dir=folder)
    final = os.path.join(folder, os.path.basename(path))
    final_stem, ext = os.path.splitext(os.path.basename(path))
    try:
        # Written under a plain name: Processing reads "v1.2.gpkg" as type "2.gpkg".
        staged = os.path.join(stage, STAGE_NAME + ext)
        if settings and settings["kind"] == export_settings.RASTER:
            written = export_settings.write_raster(layer, staged, settings, ctx, name=final_stem)
        elif settings:
            written = export_settings.write_vector(layer, staged, settings, ctx, name=final_stem)
        else:
            written = _write(layer, staged, ctx, fmt, layer_name=final_stem)
        if inp.get("style", True) and not ctx.is_canceled():
            styling.write_style(layer, written)  # inside a GeoPackage, else a .qml beside the file
        if ctx.is_canceled():
            raise RuntimeError("canceled before the file was complete; the destination was not changed")
        if not os.path.exists(staged):
            raise RuntimeError(f"nothing was written for {final}; see the Log for the reason")
        if final.lower().endswith(".shp"):
            # Old index or sidecar files of a previous shapefile would not match the new one.
            stem = final[:-4]
            for ext in _SHAPEFILE_PARTS:
                if os.path.exists(stem + ext):
                    os.remove(stem + ext)
        try:
            for name in os.listdir(stage):
                # export.shp, export.dbf, export.qml, ... -> <your name>.shp, ...
                target = final_stem + name[len(STAGE_NAME) :] if name.startswith(STAGE_NAME + ".") else name
                os.replace(os.path.join(stage, name), os.path.join(folder, target))
        except PermissionError:
            raise RuntimeError(
                f"cannot replace {final}: it is open in QGIS or another program. Close it and run again."
            ) from None
        ctx.log(f"Exported to {final}")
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
    if isinstance(layer, QgsPointCloudLayer):
        # made on the main thread, with the style set by Style nodes (see pointcloud_on_main)
        layer = runtime.adopt(layer)
        source, provider = display_source(layer, ctx)
        copy = runtime.pointcloud_on_main(source, layer.name(), provider, ctx, layer.renderer())
        return {"layer": copy if copy.isValid() else None}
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
            description=(
                "Write the layer to a file with 'Run full'. Export settings… opens QGIS's own "
                "'Save as' dialog for the incoming vector or raster (format, CRS, fields, extent, "
                "options); its choices win. Without them, Format: Automatic takes the type from the "
                "file name's ending (none: GeoPackage for vectors, GeoTIFF for rasters), or choose "
                "one under Advanced."
            ),
            inputs=[
                SocketDef("layer", T.ANY),
                SocketDef(
                    "settings",
                    T.STRING,
                    label="Export settings…",
                    optional=True,
                    meta={"widget": "export", "no_socket": True},
                ),
                SocketDef(
                    "path",
                    T.FILE,
                    label="Path",
                    meta={"widget": "save_file", "format_input": "format"},
                ),
                SocketDef(
                    "format",
                    T.STRING,
                    label="Format",
                    default=AUTOMATIC,
                    meta={"choices": [AUTOMATIC, *(f.choice for f in EXPORT_FORMATS)], "advanced": True},
                ),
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
