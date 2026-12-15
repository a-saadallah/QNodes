"""Turn every QGIS Processing algorithm into a node type.

This gives QNodes ~1000 nodes (native, GDAL, GRASS, PDAL, SAGA, ...) for free.
Parameter types are matched by their type *string*, which is stable across
QGIS 3.x and 4.x.
"""

from __future__ import annotations

from typing import Any

from qgis.core import (
    QgsApplication,
    QgsProcessingAlgorithm,
    QgsProcessingContext,
    QgsProcessingFeedback,
    QgsProcessingUtils,
)

from ..core.registry import NodeContext, NodeRegistry, NodeType, RunPolicy
from ..core.sockets import SocketDef, SocketType
from .runtime import make_context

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


def _has_flag(param, name: str) -> bool:
    """Parameter flag check that works on QGIS 3.28-3.34 (Flag*) and 3.36+/4.x (Qgis.*)."""
    try:
        from qgis.core import Qgis

        return bool(param.flags() & getattr(Qgis.ProcessingParameterFlag, name))
    except AttributeError:
        from qgis.core import QgsProcessingParameterDefinition

        return bool(param.flags() & getattr(QgsProcessingParameterDefinition, f"Flag{name}"))


def _is_integer_number(param) -> bool:
    try:
        from qgis.core import Qgis

        return param.dataType() == Qgis.ProcessingNumberParameterType.Integer
    except AttributeError:
        from qgis.core import QgsProcessingParameterNumber

        return param.dataType() == QgsProcessingParameterNumber.Integer


def _json_safe(value: Any) -> Any:
    """Defaults end up in .qgn files: keep only plain JSON values."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(v, (bool, int, float, str)) for v in value):
        return list(value)
    return None


def node_type_for_algorithm(alg: QgsProcessingAlgorithm) -> NodeType | None:
    inputs: list[SocketDef] = []
    destinations: list[str] = []
    for p in alg.parameterDefinitions():
        if p.isDestination():
            destinations.append(p.name())
            continue
        stype = PARAM_TYPES.get(p.type())
        optional = _has_flag(p, "Optional")
        if stype is None or _has_flag(p, "Hidden"):
            if optional or _has_flag(p, "Hidden"):
                continue  # unsupported optional / hidden parameter: leave it out
            return None  # unsupported required parameter: skip the algorithm
        meta: dict[str, Any] = {"processing_type": p.type()}
        if _has_flag(p, "Advanced"):
            meta["advanced"] = True
        if p.type() == "enum":
            meta["choices"] = list(p.options())
        if p.type() == "number" and _is_integer_number(p):
            stype = T.INTEGER
        if p.type() in ("number", "distance", "area", "volume", "duration", "scale"):
            for key in ("minimum", "maximum"):
                v = getattr(p, key, lambda: None)()
                if isinstance(v, (int, float)) and abs(v) < 1e12:
                    meta[key[:3]] = v
        default = _json_safe(p.defaultValue())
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
        context = make_context(ctx)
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
    """Keep temporary result layers alive after the processing context ends.
    They stay in the worker thread; runtime.release() frees them after the run."""
    if stype not in LAYER_TYPES or not isinstance(value, str):
        return value
    layer = QgsProcessingUtils.mapLayerFromString(value, context)
    if layer is None:
        return value  # a file path: fine as is
    store = context.temporaryLayerStore()
    if store.mapLayer(layer.id()) is not None:
        layer = store.takeMapLayer(layer)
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
