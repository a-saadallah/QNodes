"""Moves QGIS layers in and out of external tools as files."""

from __future__ import annotations

import os
from typing import Any

from qgis.core import QgsMapLayer, QgsPointCloudLayer, QgsRasterLayer, QgsVectorLayer

from ..core.manifest import IOAdapter, ManifestError
from ..core.registry import NodeContext
from ..core.sockets import SocketDef, SocketType
from .runtime import make_context

VECTOR_EXT = {
    "gpkg": "GPKG",
    "shp": "ESRI Shapefile",
    "geojson": "GeoJSON",
    "fgb": "FlatGeobuf",
    "csv": "CSV",
    "parquet": "Parquet",
}


def _file_of(layer: QgsMapLayer) -> str | None:
    path = layer.source().split("|")[0]
    return path if os.path.isfile(path) or os.path.isdir(path) else None


class QgisIOAdapter(IOAdapter):
    def to_file(self, value: Any, sdef: SocketDef, ctx: NodeContext) -> str:
        if not isinstance(value, QgsMapLayer):
            return super().to_file(value, sdef, ctx)
        formats = [f.lower() for f in sdef.meta.get("format", [])]
        path = _file_of(value)
        # Use the file directly when the tool accepts its format...
        if path and (not formats or os.path.splitext(path)[1].lstrip(".").lower() in formats):
            return path
        # ...otherwise convert to the first accepted format.
        if not formats:
            raise ManifestError(f"'{sdef.name}': layer is not file based and no format is declared")
        ext = formats[0]
        out = os.path.join(ctx.temp_dir, f"{ctx.node_id}_{sdef.name}.{ext}")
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
            layer = QgsPointCloudLayer(path, name, "pdal")
        else:
            return path
        if not layer.isValid():
            raise ManifestError(f"result '{path}' could not be opened as {sdef.type.value}")
        return layer
