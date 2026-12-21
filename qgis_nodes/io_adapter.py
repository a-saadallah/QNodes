"""Moves QGIS layers in and out of external tools as files."""

from __future__ import annotations

import os
import uuid
from typing import Any

from qgis.core import QgsMapLayer, QgsPointCloudLayer, QgsRasterLayer, QgsVectorLayer

from ..core.manifest import IOAdapter, ManifestError
from ..core.registry import NodeContext
from ..core.sockets import SocketDef, SocketType
from . import mainthread
from .runtime import make_context, open_pointcloud

VECTOR_EXT = {
    "gpkg": "GPKG",
    "shp": "ESRI Shapefile",
    "geojson": "GeoJSON",
    "fgb": "FlatGeobuf",
    "csv": "CSV",
    "parquet": "Parquet",
}


POINTCLOUD_EXT = {"las", "laz", "copc.laz", "e57", "ply"}


def _formats_for(layer: QgsMapLayer, sdef: SocketDef) -> list[str]:
    """The accepted formats that fit this kind of layer (an input may take rasters and
    vectors: "format: [tif, shp]")."""
    formats = [f.lower() for f in sdef.meta.get("format", [])]
    if isinstance(layer, QgsVectorLayer):
        fit = [f for f in formats if f in VECTOR_EXT]
    elif isinstance(layer, QgsPointCloudLayer):
        fit = [f for f in formats if f in POINTCLOUD_EXT]
    else:
        fit = [f for f in formats if f not in VECTOR_EXT and f not in POINTCLOUD_EXT]
    return fit or formats


def _file_of(layer: QgsMapLayer) -> str | None:
    path = layer.source().split("|")[0]
    return path if os.path.isfile(path) or os.path.isdir(path) else None


class QgisIOAdapter(IOAdapter):
    def to_file(self, value: Any, sdef: SocketDef, ctx: NodeContext) -> str:
        if not isinstance(value, QgsMapLayer):
            return super().to_file(value, sdef, ctx)
        formats = _formats_for(value, sdef)
        path = _file_of(value)
        # Use the file directly when the tool accepts its format...
        if path and (not formats or os.path.splitext(path)[1].lstrip(".").lower() in formats):
            return path
        return self._convert(value, sdef, ctx, formats)

    def copy_to_file(self, value: Any, sdef: SocketDef, ctx: NodeContext) -> str:
        """A new file the tool may change (it never gets the user's own file)."""
        if not isinstance(value, QgsMapLayer):
            return super().copy_to_file(value, sdef, ctx)
        return self._convert(value, sdef, ctx, _formats_for(value, sdef), unique=True)

    def _convert(self, value: QgsMapLayer, sdef: SocketDef, ctx: NodeContext, formats, unique=False) -> str:
        """The layer written to the first accepted format, in the temp folder."""
        if not formats:
            raise ManifestError(f"'{sdef.name}': layer is not file based and no format is declared")
        ext = formats[0]
        tag = "_" + uuid.uuid4().hex[:8] if unique else ""
        out = os.path.join(ctx.temp_dir, f"{ctx.node_id}_{sdef.name}{tag}.{ext}")
        import processing

        if isinstance(value, QgsVectorLayer):
            if ext not in VECTOR_EXT:
                raise ManifestError(f"cannot convert a vector layer to .{ext}")
            processing.run("native:savefeatures", {"INPUT": value, "OUTPUT": out}, context=make_context(ctx))
        elif isinstance(value, QgsRasterLayer):
            processing.run("gdal:translate", {"INPUT": value, "OUTPUT": out}, context=make_context(ctx))
        elif isinstance(value, QgsPointCloudLayer):
            processing.run("pdal:convertformat", {"INPUT": value, "OUTPUT": out}, context=make_context(ctx))
        else:
            raise ManifestError(f"cannot convert {type(value).__name__} for '{sdef.name}'")
        return out

    def from_file(self, path: str, sdef: SocketDef, ctx: NodeContext) -> Any:
        name = f"{sdef.name}"
        if sdef.type == SocketType.VECTOR:
            layer = QgsVectorLayer(path, name, "ogr")
        elif sdef.type == SocketType.RASTER:
            layer = QgsRasterLayer(path, name)
        elif sdef.type == SocketType.POINTCLOUD:
            # On the main thread, like every point cloud layer (see runtime.prepare_resources)
            layer = mainthread.call(lambda: open_pointcloud(path, name), ctx.feedback)
        else:
            return path
        if not layer.isValid():
            raise ManifestError(f"result '{path}' could not be opened as {sdef.type.value}")
        return layer
