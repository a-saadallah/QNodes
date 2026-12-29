"""Turn every QGIS Processing algorithm into a node type.

This gives QNodes every algorithm QGIS has (native, GDAL, GRASS, PDAL, plugin
providers, ...). Every parameter type is supported:

- Data and simple values become sockets with an inline field: layers
  (several layers = multi-input socket), numbers, booleans, text, choices,
  fields and bands (listed from the connected layer), expressions (edited in
  the QGIS expression builder), CRS, extent, point, file.
- Data-defined ("dynamic") parameters also take an expression: from a link,
  Alt+click, or the ƒ button in the parameter panel.
- Everything else (field mapping, aggregates, matrices, layouts, the raster
  calculator expression, plugin-specific widgets, ...) is a setting edited
  with QGIS's own Processing widget in the node's parameter panel.

Parameter types are matched by their type *string*, which is stable across
QGIS 3.x and 4.x and also covers types added by plugins.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsMapLayer,
    QgsProcessingAlgorithm,
    QgsProcessingContext,
    QgsProcessingFeedback,
    QgsProcessingParameterPointCloudDestination,
    QgsProcessingUtils,
)

from ..core.registry import NodeContext, NodeRegistry, NodeType, RunPolicy
from ..core.sockets import SocketDef, SocketType
from . import mainthread, qvalues, runtime

T = SocketType

# Parameter type -> socket type, for parameters that get a socket.
PARAM_TYPES: dict[str, SocketType] = {
    "source": T.VECTOR,
    "vector": T.VECTOR,
    "raster": T.RASTER,
    "pointcloud": T.POINTCLOUD,
    "mesh": T.MESH,
    "layer": T.ANY,
    "multilayer": T.ANY,  # refined from the layer type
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
    "geometry": T.STRING,
    "color": T.STRING,
}

# Inline editor for parameter types that are not plain text/number fields.
WIDGETS: dict[str, str] = {
    "field": "field",
    "band": "band",
    "expression": "expression",
    "crs": "crs",
    "extent": "extent",
    "point": "point",
    "geometry": "geometry",
    "color": "color",
}

# Settings that may refer to project layers, layouts or themes: these
# algorithms run on the main thread with the project attached.
PROJECT_TYPES = {
    "layout",
    "layoutitem",
    "maptheme",
    "tininputlayers",
    "dxflayers",
    "alignrasterlayers",
    "vectortilewriterlayers",
    "idw_interpolation_data",
    "annotation",
}

OUTPUT_TYPES: dict[str, SocketType] = {
    "outputVector": T.VECTOR,
    "outputRaster": T.RASTER,
    "outputPointCloud": T.POINTCLOUD,
    "outputMesh": T.MESH,
    "outputMapLayer": T.ANY,
    "outputLayer": T.ANY,
    "outputMultilayer": T.ANY,
    "outputNumber": T.NUMBER,
    "outputString": T.STRING,
    "outputBoolean": T.BOOL,
    "outputFile": T.FILE,
    "outputHtml": T.FILE,
    "outputFolder": T.FILE,
    "outputVectorTile": T.FILE,
    "outputVariant": T.ANY,
}

LAYER_TYPES = {T.VECTOR, T.RASTER, T.POINTCLOUD, T.MESH, T.ANY}
NUMBER_TYPES = {"number", "distance", "area", "volume", "duration", "scale"}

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
    "native:setlayerstyle",
    "native:setprojectvariable",
    "native:savelog",
    "native:raiseexception",
    "native:raisewarning",
    "native:raisemessage",
    # Selection tools: they would only select features in a private copy.
    "native:selectbylocation",
    "native:selectwithindistance",
    "qgis:selectbyattribute",
    "qgis:selectbyexpression",
    "qgis:randomselection",
    "qgis:randomselectionwithinsubsets",
    "qgis:eliminateselectedpolygons",
    # Change the input layer or the project in place.
    "native:createattributeindex",
    "native:transferannotationsfrommain",
}

# QgsProcessing.SourceType values (stable ints in QGIS 3 and 4).
_SOURCE_TYPE_SOCKET = {
    -1: T.VECTOR,
    0: T.VECTOR,
    1: T.VECTOR,
    2: T.VECTOR,
    5: T.VECTOR,
    3: T.RASTER,
    4: T.FILE,
}
_SOURCE_TYPE_SOCKET.update({6: T.MESH, 8: T.POINTCLOUD})


def _int(e: Any) -> int:
    return int(e.value) if hasattr(e, "value") else int(e)


def _has_flag(param, name: str) -> bool:
    """Parameter flag check that works on QGIS 3.28-3.34 (Flag*) and 3.36+/4.x (Qgis.*)."""
    try:
        from qgis.core import Qgis

        return bool(param.flags() & getattr(Qgis.ProcessingParameterFlag, name))
    except AttributeError:
        from qgis.core import QgsProcessingParameterDefinition

        return bool(param.flags() & getattr(QgsProcessingParameterDefinition, f"Flag{name}"))


def _alg_flag(alg, name: str) -> bool:
    try:
        from qgis.core import Qgis

        return bool(alg.flags() & getattr(Qgis.ProcessingAlgorithmFlag, name))
    except AttributeError:
        return bool(alg.flags() & getattr(QgsProcessingAlgorithm, f"Flag{name}", 0))


def _is_integer_number(param) -> bool:
    from qgis.core import Qgis

    return param.dataType() == Qgis.ProcessingNumberParameterType.Integer


def _call(obj, name: str, default: Any = None) -> Any:
    fn = getattr(obj, name, None)
    if fn is None:
        return default
    try:
        return fn()
    except Exception:
        return default


def _default(param) -> Any:
    """Defaults end up in .qgn files: store them as JSON."""
    value = param.defaultValue()
    try:
        return qvalues.encode(value)
    except TypeError:
        return None


# String parameters that name the field an algorithm writes, and the layer whose
# fields can be picked there (QGIS's own field calculator offers the same choice).
FIELD_NAME_TARGETS = {
    ("native:fieldcalculator", "FIELD_NAME"): "INPUT",
    ("qgis:fieldcalculator", "FIELD_NAME"): "INPUT",
    ("qgis:advancedpythonfieldcalculator", "FIELD_NAME"): "INPUT",
}


def socket_for_parameter(p) -> SocketDef | None:
    """The input socket for a Processing parameter (None: hidden)."""
    if _has_flag(p, "Hidden"):
        return None
    ptype = p.type()
    meta: dict[str, Any] = {"processing_type": ptype}
    if _has_flag(p, "Advanced"):
        meta["advanced"] = True
    stype = PARAM_TYPES.get(ptype)
    if stype is None:
        # A setting with its own Processing widget (field mapping, aggregates, matrix,
        # layouts, plugin types, ...). Edited in the parameter panel, no socket.
        stype = T.ANY
        meta.update(widget="processing", no_socket=True)
    if ptype in WIDGETS:
        meta["widget"] = WIDGETS[ptype]
    parent = _call(p, "parentLayerParameterName")
    if parent:
        meta["parent"] = parent

    if ptype == "multilayer":
        stype = _SOURCE_TYPE_SOCKET.get(_int(p.layerType()), T.ANY)
        meta["multi"] = True
    elif ptype == "enum":
        meta["choices"] = list(p.options())
        if _call(p, "usesStaticStrings", False):
            meta["static_strings"] = True
            stype = T.STRING
        if p.allowMultiple():
            meta["multiple"] = True
    elif ptype == "field":
        if p.allowMultiple():
            meta["multiple"] = True
        meta["field_type"] = _int(p.dataType())
    elif ptype == "band":
        if p.allowMultiple():
            meta["multiple"] = True
    elif ptype == "expression":
        kind = _call(p, "expressionType")
        if kind is not None:
            meta["expression_type"] = _int(kind)  # 0 QGIS, 1 point cloud, 2 raster calculator
    elif ptype == "string" and _call(p, "multiLine", False):
        meta["multiline"] = True
    elif ptype == "file":
        meta["widget"] = "folder" if _int(p.behavior()) == 1 else "open_file"
        if p.extension():
            meta["extension"] = p.extension()
    elif ptype in NUMBER_TYPES:
        if ptype == "number" and _is_integer_number(p):
            stype = T.INTEGER
        for key in ("minimum", "maximum"):
            v = _call(p, key)
            if isinstance(v, (int, float)) and abs(v) < 1e12:
                meta[key[:3]] = v
    if p.isDynamic():
        # Data-defined: also takes an expression evaluated per feature.
        meta["dynamic"] = True
        meta["accepts"] = ["field", "string"]
        layer_param = _call(p, "dynamicLayerParameterName")
        if layer_param:
            meta["parent"] = layer_param

    return SocketDef(
        p.name(),
        stype,
        label=p.description(),
        default=_default(p),
        optional=_has_flag(p, "Optional"),
        meta=meta,
    )


def _writes_copc(p) -> bool:
    """A point cloud output that can be written as COPC (QGIS's PDAL tools: the default is LAS)."""
    if not isinstance(p, QgsProcessingParameterPointCloudDestination):
        return False
    try:
        return "copc.laz" in p.supportedOutputPointCloudLayerExtensions()
    except (AttributeError, RuntimeError):
        return False


def _copc_output(ctx: NodeContext, name: str) -> str:
    # A COPC file opens without indexing: QGIS would index a LAS result in the background
    # once shown, and removing it before that is done crashes QGIS (runtime.pointcloud_on_main).
    os.makedirs(ctx.temp_dir, exist_ok=True)
    return os.path.join(ctx.temp_dir, f"{ctx.node_id or 'alg'}_{name}_{uuid.uuid4().hex[:8]}.copc.laz")


def node_type_for_algorithm(alg: QgsProcessingAlgorithm) -> NodeType | None:
    inputs: list[SocketDef] = []
    destinations: list[str] = []
    copc_outputs: set[str] = set()
    needs_project = False
    for p in alg.parameterDefinitions():
        if p.isDestination():
            destinations.append(p.name())
            if _writes_copc(p):
                copc_outputs.add(p.name())
            continue
        if p.type() in PROJECT_TYPES:
            needs_project = True
        sdef = socket_for_parameter(p)
        if sdef is not None:
            parent = FIELD_NAME_TARGETS.get((alg.id(), p.name()))
            if parent and sdef.type == T.STRING:
                # Name of the field to write: pick an existing field (to update it) or type a new one.
                sdef.meta.update(widget="field_name", parent=parent, type_param="FIELD_TYPE")
            inputs.append(sdef)

    outputs = [
        SocketDef(o.name(), OUTPUT_TYPES.get(o.type(), T.ANY), label=o.description())
        for o in alg.outputDefinitions()
        if o.type() != "outputBranch"
    ]
    alg_id = alg.id()
    main_thread = needs_project or _alg_flag(alg, "NoThreading")
    by_name = {s.name: s for s in inputs}

    def compute(ctx: NodeContext, values: dict[str, Any]) -> dict[str, Any]:
        import processing  # imported late: only available once Processing is loaded

        project_crs = ctx.resources.get(runtime.PROJECT_CRS_KEY)
        params = {
            k: prepare_value(by_name[k], v, project_crs)
            for k, v in values.items()
            if v is not None and k in by_name
        }
        for s in inputs:  # unset CRS parameters that default to the project CRS
            if s.name not in params and s.default == PROJECT_CRS and _valid(project_crs):
                params[s.name] = QgsCoordinateReferenceSystem(project_crs)
        for d in destinations:
            params[d] = _copc_output(ctx, d) if d in copc_outputs else "TEMPORARY_OUTPUT"
        feedback = ctx.feedback or QgsProcessingFeedback()

        def run() -> dict[str, Any]:
            context = runtime.make_context(ctx, with_project=main_thread)
            result = processing.run(
                alg_id, params, context=context, feedback=feedback, is_child_algorithm=True
            )
            return {o.name: _take_output(result.get(o.name), o.type, context) for o in outputs}

        if not main_thread or mainthread.on_main_thread():
            return run()

        # Hand the input layers to the main thread for the call, and take back
        # inputs and results afterwards.
        layers = list(params.values())
        runtime.let_go(layers)

        def run_on_main() -> dict[str, Any]:
            runtime.adopt(layers)
            try:
                return runtime.let_go(run())
            finally:
                runtime.let_go(layers)

        try:
            out = mainthread.call(run_on_main, feedback)
        finally:
            runtime.adopt(layers)
        return {k: runtime.adopt(v) for k, v in out.items()}

    provider = alg.provider().name() if alg.provider() else "Other"
    return NodeType(
        id=alg_id,
        label=alg.displayName(),
        category=f"Processing / {provider} / {alg.group() or 'General'}",
        inputs=inputs,
        outputs=outputs,
        compute=compute,
        description=alg.shortDescription() or "",
        default_policy=RunPolicy.MANUAL if _alg_flag(alg, "NoThreading") else RunPolicy.AUTO,
        version=3,  # 3: project CRS filled in (older cached results may lack a CRS)
    )


PROJECT_CRS = "ProjectCrs"  # Processing's default for "use the project's CRS"


def _valid(crs) -> bool:
    return crs is not None and crs.isValid()


def _split_crs(text: str):
    """ "numbers [crs]" -> ("numbers", crs or None). An unreadable CRS ("[Unknown CRS]",
    which QGIS writes for extents without one) counts as no CRS."""
    if "[" not in text:
        return text, None
    numbers, _, rest = text.partition("[")
    crs = QgsCoordinateReferenceSystem(rest.rstrip().rstrip("]").strip())
    return numbers.strip(), crs if crs.isValid() else None


def _numbers(text: str, count: int) -> list[float] | None:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != count:
        return None
    try:
        return [float(p) for p in parts]
    except ValueError:
        return None


def with_project_crs(sdef: SocketDef, value: Any, project_crs) -> Any:
    """Runs have no project (it lives in the main thread), so Processing cannot fall
    back to the project CRS by itself: values that rely on it get it here.
    Without this, results come out with an unknown CRS (in the right place)."""
    if not _valid(project_crs):
        return value
    ptype = sdef.meta.get("processing_type")
    if ptype == "crs" and value in (PROJECT_CRS, ""):
        return QgsCoordinateReferenceSystem(project_crs)
    if ptype == "extent":
        from qgis.core import QgsRectangle, QgsReferencedRectangle

        if isinstance(value, QgsReferencedRectangle):
            return value
        if isinstance(value, QgsRectangle):
            return QgsReferencedRectangle(value, project_crs)
        if isinstance(value, str):
            text, crs = _split_crs(value)
            n = _numbers(text, 4) if crs is None else None
            if n is not None:  # "xmin,xmax,ymin,ymax" (Processing's order)
                return QgsReferencedRectangle(QgsRectangle(n[0], n[2], n[1], n[3]), project_crs)
    if ptype == "point" and isinstance(value, str):
        text, crs = _split_crs(value)
        n = _numbers(text, 2) if crs is None else None
        if n is not None:
            from qgis.core import QgsPointXY, QgsReferencedPointXY

            return QgsReferencedPointXY(QgsPointXY(n[0], n[1]), project_crs)
    return value


def prepare_value(sdef: SocketDef, value: Any, project_crs=None) -> Any:
    """A node value (link or stored) -> what Processing expects for this parameter."""
    if isinstance(value, str) and type(value) is not str:
        value = str(value)  # field nodes' Expr: PyQt5 would pass a str subclass as an opaque object
    value = qvalues.decode(value)
    if sdef.meta.get("dynamic") and isinstance(value, str) and sdef.type != T.STRING:
        from qgis.core import QgsProperty

        return QgsProperty.fromExpression(value)  # an expression linked into a data-defined value
    if isinstance(value, QgsMapLayer):
        if sdef.type == T.EXTENT:
            from qgis.core import QgsReferencedRectangle

            return QgsReferencedRectangle(value.extent(), value.crs())
        if sdef.type == T.CRS:
            return QgsCoordinateReferenceSystem(value.crs())
    return with_project_crs(sdef, value, project_crs)


def _take_output(value: Any, stype: SocketType, context: QgsProcessingContext) -> Any:
    """Keep temporary result layers alive after the processing context ends.
    They stay in the worker thread; runtime.release() frees them after the run."""
    if isinstance(value, (list, tuple)):  # multiple layers output
        return [_take_output(v, stype, context) for v in value]
    if stype not in LAYER_TYPES or not isinstance(value, str):
        return value
    if stype == T.POINTCLOUD:  # made on the main thread (see runtime.prepare_resources)
        if not os.path.exists(value):
            # QGIS's PDAL tools report success when pdal_wrench fails (e.g. an expression it
            # could not translate), and the COPC writer writes no file for zero points.
            raise ValueError(
                "no point cloud was written: no points are left, or the tool failed "
                "(its messages are in the log)"
            )
        name = os.path.basename(value).split(".", 1)[0] or "point cloud"
        layer = runtime.pointcloud_on_main(value, name, "pdal")
        return layer if layer.isValid() else value
    layer = QgsProcessingUtils.mapLayerFromString(value, context)
    if layer is None:
        return value  # a file path: fine as is
    # takeResultLayer, not temporaryLayerStore(): a store wrapper can be a stale one left
    # by an earlier context at the same address ("QgsMapLayerStore has been deleted").
    taken = context.takeResultLayer(layer.id())
    return taken if taken is not None else layer


def register(registry: NodeRegistry) -> tuple[int, int]:
    """Register all algorithms. Returns (registered, skipped)."""
    mainthread.init()
    added = skipped = 0
    for alg in QgsApplication.processingRegistry().algorithms():
        # Offer what QGIS offers: algorithms shown in the toolbox or the modeler,
        # including deprecated ones QGIS still shows (e.g. the raster calculator in 3.44).
        in_toolbox = not _alg_flag(alg, "HideFromToolbox")
        in_modeler = not _alg_flag(alg, "HideFromModeler")
        hidden = not (in_toolbox or in_modeler) or (_alg_flag(alg, "Deprecated") and not in_toolbox)
        own = alg.provider() is not None and alg.provider().id() == "qnodes"  # our groups as tools
        if alg.id() in SKIP_ALGORITHMS or hidden or own:
            skipped += 1
            continue
        try:
            nt = node_type_for_algorithm(alg)
        except Exception:  # a broken third-party algorithm must not stop the others
            nt = None
        if nt is None or nt.id in registry:
            skipped += 1
            continue
        registry.register(nt)
        added += 1
    return added, skipped
