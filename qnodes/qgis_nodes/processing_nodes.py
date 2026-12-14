"""Turn every QGIS Processing algorithm into a node type.

This gives QNodes ~1000 nodes (native, GDAL, GRASS, PDAL, SAGA, ...) for free.
Parameter types are matched by their type *string*, which is stable across
QGIS 3.x and 4.x.
"""

from __future__ import annotations

from typing import Any

from qgis.core import (
    QgsApplication,
    QgsMapLayer,
    QgsProcessingAlgorithm,
    QgsProcessingContext,
    QgsProcessingFeedback,
    QgsProcessingUtils,
    QgsProject,
)
from qgis.PyQt.QtCore import QCoreApplication

from ..core.registry import NodeContext, NodeRegistry, NodeType, RunPolicy
from ..core.sockets import SocketDef, SocketType

T = SocketType

PARAM_TYPES: dict[str, SocketType] = {
    "source": T.VECTOR,
    "vector": T.VECTOR,
    "raster": T.RASTER,
    "pointcloud": T.POINTCLOUD,
    "mesh": T.MESH,
    "layer": T.ANY,
    "number": T.NUMBER,
    "distance": T.NUMBER,
    "area": T.NUMBER,
    "volume": T.NUMBER,
    "duration": T.NUMBER,
    "scale": T.NUMBER,
    "boolean": T.BOOL,
    "string": T.STRING,
    "expression": T.FIELD,
    "field": T.STRING,
    "band": T.INTEGER,
    "enum": T.INTEGER,
    "crs": T.CRS,
    "extent": T.EXTENT,
    "file": T.FILE,
    "point": T.STRING,
    "datetime": T.STRING,
}

OUTPUT_TYPES: dict[str, SocketType] = {
    "outputVector": T.VECTOR,
    "outputRaster": T.RASTER,
    "outputPointCloud": T.POINTCLOUD,
    "outputMesh": T.MESH,
    "outputMapLayer": T.ANY,
    "outputNumber": T.NUMBER,
    "outputString": T.STRING,
    "outputBoolean": T.BOOL,
    "outputFile": T.FILE,
    "outputHtml": T.FILE,
    "outputFolder": T.FILE,
}

LAYER_TYPES = {T.VECTOR, T.RASTER, T.POINTCLOUD, T.MESH, T.ANY}

# Algorithms that change their input data in place (QNodes is non-destructive)
# or only make sense interactively. Extend as needed.
SKIP_ALGORITHMS = {
    "native:truncatetable",
    "native:definecurrentprojection",
    "qgis:definecurrentprojection",
    "gdal:assignprojection",
    "native:createspatialindex",
    "native:setlayerencoding",
    "native:loadlayer",
}


def _is_optional(param) -> bool:
    try:  # QGIS 3.36+ / 4.x
        from qgis.core import Qgis

        return bool(param.flags() & Qgis.ProcessingParameterFlag.Optional)
    except AttributeError:
        from qgis.core import QgsProcessingParameterDefinition

        return bool(param.flags() & QgsProcessingParameterDefinition.FlagOptional)


def node_type_for_algorithm(alg: QgsProcessingAlgorithm) -> NodeType | None:
    inputs: list[SocketDef] = []
    destinations: list[str] = []
    for p in alg.parameterDefinitions():
        if p.isDestination():
            destinations.append(p.name())
            continue
        stype = PARAM_TYPES.get(p.type())
        optional = _is_optional(p)
        if stype is None:
            if optional:
                continue  # unsupported optional parameter: just leave it out
            return None  # unsupported required parameter: skip the algorithm
        meta: dict[str, Any] = {"processing_type": p.type()}
        if p.type() == "enum":
            meta["choices"] = list(p.options())
        default = p.defaultValue()
        inputs.append(
            SocketDef(p.name(), stype, label=p.description(), default=default, optional=optional, meta=meta)
        )

    outputs = [
        SocketDef(o.name(), OUTPUT_TYPES.get(o.type(), T.ANY), label=o.description())
        for o in alg.outputDefinitions()
    ]
    alg_id = alg.id()

    def compute(ctx: NodeContext, values: dict[str, Any]) -> dict[str, Any]:
        import processing  # imported late: only available once Processing is loaded

        params = {k: v for k, v in values.items() if v is not None}
        for d in destinations:
            params[d] = "TEMPORARY_OUTPUT"
        context = QgsProcessingContext()
        context.setProject(QgsProject.instance())
        feedback = ctx.feedback or QgsProcessingFeedback()
        result = processing.run(alg_id, params, context=context, feedback=feedback, is_child_algorithm=True)
        return {o.name: _take_output(result.get(o.name), o.type, context) for o in outputs}

    provider = alg.provider().name() if alg.provider() else "Other"
    return NodeType(
        id=alg_id,
        label=alg.displayName(),
        category=f"Processing / {provider} / {alg.group() or 'General'}",
        inputs=inputs,
        outputs=outputs,
        compute=compute,
        description=alg.shortDescription() or "",
        default_policy=RunPolicy.AUTO,
    )


def _take_output(value: Any, stype: SocketType, context: QgsProcessingContext) -> Any:
    """Keep temporary result layers alive after the processing context ends,
    and hand them to the main thread (results are created in a worker)."""
    if stype not in LAYER_TYPES or not isinstance(value, str):
        return value
    layer = QgsProcessingUtils.mapLayerFromString(value, context)
    if layer is None:
        return value  # a file path: fine as is
    store = context.temporaryLayerStore()
    if store.mapLayer(layer.id()) is not None:
        layer = store.takeMapLayer(layer)
    if isinstance(layer, QgsMapLayer):
        layer.moveToThread(QCoreApplication.instance().thread())
    return layer


def register(registry: NodeRegistry) -> tuple[int, int]:
    """Register all algorithms. Returns (registered, skipped)."""
    added = skipped = 0
    for alg in QgsApplication.processingRegistry().algorithms():
        if alg.id() in SKIP_ALGORITHMS:
            skipped += 1
            continue
        nt = node_type_for_algorithm(alg)
        if nt is None or nt.id in registry:
            skipped += 1
            continue
        registry.register(nt)
        added += 1
    return added, skipped
