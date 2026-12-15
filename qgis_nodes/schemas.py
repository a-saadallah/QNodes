"""What a node output looks like: fields, geometry, bands, CRS, a few sample features.

Field, band and expression pickers, and the parameter panel, need the layer
that is connected upstream. After every run the main thread records a small
"schema" of each layer output: for vector layers a memory layer with the same
fields, geometry type and CRS and up to SAMPLE_FEATURES features (so the
expression builder can preview values); for other layers just the source.
`make()` returns a new layer each time; the caller owns it.

Layer input nodes need no run: their project layer is used directly.
"""

from __future__ import annotations

from typing import Any

from qgis.core import (
    QgsFeatureRequest,
    QgsMapLayer,
    QgsMeshLayer,
    QgsPointCloudLayer,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
)

SAMPLE_FEATURES = 20


class Schema:
    def __init__(self, layer: QgsMapLayer | None = None, source: tuple | None = None) -> None:
        self._sample = layer  # main-thread vector sample
        self._source = source  # (class, uri, name, provider)

    def make(self) -> QgsMapLayer | None:
        if self._sample is not None:
            copy = self._sample.materialize(QgsFeatureRequest())
            copy.setName(self._sample.name())
            return copy
        if self._source is not None:
            cls, uri, name, provider = self._source
            layer = cls(uri, name, provider)
            return layer if layer.isValid() else None
        return None


def capture(value: Any) -> Schema | list[Schema] | None:
    """Main thread, after a run: record what a node output looks like."""
    if isinstance(value, (list, tuple)):
        schemas = [capture(v) for v in value]
        return [s for s in schemas if isinstance(s, Schema)] or None
    if isinstance(value, QgsVectorLayer):
        try:
            sample = value.materialize(QgsFeatureRequest().setLimit(SAMPLE_FEATURES))
        except Exception:
            return None
        sample.setName(value.name())
        return Schema(layer=sample)
    for cls in (QgsRasterLayer, QgsPointCloudLayer, QgsMeshLayer):
        if isinstance(value, cls):
            return Schema(source=(cls, value.source(), value.name(), value.providerType()))
    return None


def from_layer_ref(ref: Any, layer_type: str) -> QgsMapLayer | None:
    """A layer input node's value (project layer id or file path) -> a layer."""
    if not isinstance(ref, str) or not ref:
        return None
    layer = QgsProject.instance().mapLayer(ref)
    if layer is not None:
        return layer
    cls = {"vector": QgsVectorLayer, "raster": QgsRasterLayer, "pointcloud": QgsPointCloudLayer}.get(
        layer_type
    )
    if cls is None:
        return None
    provider = {"vector": "ogr", "raster": "gdal", "pointcloud": "pdal"}[layer_type]
    layer = cls(ref, ref.replace("\\", "/").rsplit("/", 1)[-1], provider)
    return layer if layer.isValid() else None
