"""Node groups from the group library as Processing tools (Processing Toolbox › QNodes).

The group's inputs are the tool's parameters and its outputs the tool's outputs, so a
saved group works in the toolbox, in batch mode, in Model Builder and from Python
(``processing.run("qnodes:<name>", {...})``). A run expands the group like the editor
does (core/nodegroups.flatten) and evaluates it on all data with the QNodes engine.

Threads: prepareAlgorithm (main thread) reads the parameters and copies layers,
processAlgorithm (often a worker) runs the engine and writes the outputs,
postProcessAlgorithm (main thread) frees what the run made.
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable

from qgis.core import (
    QgsMapLayer,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingOutputBoolean,
    QgsProcessingOutputNumber,
    QgsProcessingOutputString,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterCrs,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExpression,
    QgsProcessingParameterExtent,
    QgsProcessingParameterFile,
    QgsProcessingParameterMeshLayer,
    QgsProcessingParameterNumber,
    QgsProcessingParameterRasterDestination,
    QgsProcessingParameterRasterLayer,
    QgsProcessingParameterString,
    QgsProcessingParameterVectorDestination,
    QgsProcessingParameterVectorLayer,
    QgsProcessingProvider,
    QgsRasterFileWriter,
    QgsRasterLayer,
    QgsVectorFileWriter,
    QgsVectorLayer,
)

from ..core import grouplib, nodegroups
from ..core.engine import Engine, RunMode, Status
from ..core.graph import Graph, Link, Node
from ..core.registry import NodeType
from ..core.sockets import SocketDef
from ..core.sockets import SocketType as T
from . import runtime

PROVIDER_ID = "qnodes"
PARAM_TYPE = "qnodes.tool_parameter"
VIEWER = "qnodes.viewer"


def tool_name(entry, taken: set[str]) -> str:
    """The algorithm name: the group's name in lower case (``qnodes:clean_parcels``)."""
    base = re.sub(r"[^a-z0-9]+", "_", entry.name.lower()).strip("_") or "group"
    name, n = base, 1
    while name in taken:  # two groups of the same name (my and the team library)
        name = f"{base}_{entry.id[:6]}" if n == 1 else f"{base}_{entry.id[:6]}_{n}"
        n += 1
    return name


def _choice_values(sdef: SocketDef) -> list[str]:
    return [str(c) for c in sdef.meta.get("choices") or []]


def parameter_for(sdef: SocketDef):
    """The Processing parameter for a group input."""
    name, label = sdef.name, sdef.display_name
    optional, default = sdef.optional, sdef.default
    t = sdef.type
    if t == T.VECTOR:
        return QgsProcessingParameterVectorLayer(
            name, label, [QgsProcessing.SourceType.TypeVectorAnyGeometry], None, optional
        )
    if t == T.RASTER:
        return QgsProcessingParameterRasterLayer(name, label, None, optional)
    if t == T.POINTCLOUD:
        from qgis.core import QgsProcessingParameterPointCloudLayer

        return QgsProcessingParameterPointCloudLayer(name, label, None, optional)
    if t == T.MESH:
        return QgsProcessingParameterMeshLayer(name, label, None, optional)
    choices = _choice_values(sdef)
    if choices:
        index = choices.index(default) if isinstance(default, str) and default in choices else default
        multiple = bool(sdef.meta.get("multiple"))
        return QgsProcessingParameterEnum(name, label, choices, multiple, index, optional)
    if t in (T.NUMBER, T.INTEGER):
        kind = (
            QgsProcessingParameterNumber.Type.Integer
            if t == T.INTEGER
            else QgsProcessingParameterNumber.Type.Double
        )
        p = QgsProcessingParameterNumber(name, label, kind, default, optional)
        if "min" in sdef.meta:
            p.setMinimum(sdef.meta["min"])
        if "max" in sdef.meta:
            p.setMaximum(sdef.meta["max"])
        return p
    if t == T.BOOL:
        return QgsProcessingParameterBoolean(name, label, bool(default), optional)
    if t == T.CRS:
        return QgsProcessingParameterCrs(name, label, default, optional)
    if t == T.EXTENT:
        return QgsProcessingParameterExtent(name, label, default, optional)
    if t == T.FILE:
        return QgsProcessingParameterFile(name, label, defaultValue=default, optional=optional)
    if t == T.FIELD:  # an expression (what Processing expression parameters are here)
        text = None if default is None else str(default)
        return QgsProcessingParameterExpression(name, label, text, None, optional)
    text = default if isinstance(default, str) else None
    return QgsProcessingParameterString(name, label, text, bool(sdef.meta.get("multiline")), optional)


def output_for(sdef: SocketDef, name: str):
    """(is a destination parameter, the parameter / output) for a group output."""
    label = sdef.display_name
    if sdef.type == T.VECTOR:
        return True, QgsProcessingParameterVectorDestination(name, label)
    if sdef.type == T.RASTER:
        return True, QgsProcessingParameterRasterDestination(name, label)
    if sdef.type in (T.NUMBER, T.INTEGER):
        return False, QgsProcessingOutputNumber(name, label)
    if sdef.type == T.BOOL:
        return False, QgsProcessingOutputBoolean(name, label)
    return False, QgsProcessingOutputString(name, label)


class _ToolRegistry:
    """The plugin's node types plus one that hands a parameter value to the graph."""

    def __init__(self, base, values: dict[str, Any]) -> None:
        self.base = base
        self.param = NodeType(
            PARAM_TYPE,
            "Tool parameter",
            "Utilities",
            [SocketDef("key", T.STRING)],
            [SocketDef("value", T.ANY)],
            lambda ctx, inp: {"value": runtime.adopt(values.get(inp["key"]))},
            cache=False,
        )
        self.output_sampler = None
        self.manifests = getattr(base, "manifests", {})

    def get(self, type_id: str) -> NodeType:
        return self.param if type_id == PARAM_TYPE else self.base.get(type_id)

    def __contains__(self, type_id: str) -> bool:
        return type_id == PARAM_TYPE or type_id in self.base

    def __iter__(self):
        yield from self.base
        yield self.param


class GroupAlgorithm(QgsProcessingAlgorithm):
    def __init__(self, entry, name: str, registry_source: Callable[[], Any]) -> None:
        super().__init__()
        self.entry = entry
        self._name = name
        self.registry_source = registry_source
        self.outputs_map: dict[str, str] = {}  # group output name -> tool output name
        self._run: dict[str, Any] = {}

    # ---- description ----
    def createInstance(self):  # noqa: N802
        return GroupAlgorithm(self.entry, self._name, self.registry_source)

    def name(self) -> str:
        return self._name

    def displayName(self) -> str:  # noqa: N802
        return self.entry.name

    def group(self) -> str:
        return self.entry.source or "Library"

    def groupId(self) -> str:  # noqa: N802
        return re.sub(r"[^a-z0-9]+", "_", self.group().lower())

    def shortHelpString(self) -> str:  # noqa: N802
        ins = ", ".join(s.display_name for s in self.entry.inputs) or "none"
        outs = ", ".join(s.display_name for s in self.entry.outputs) or "none"
        return (
            f"QNodes node group “{self.entry.name}” ({self.entry.node_count} nodes) from "
            f"{self.entry.source or 'the group library'}.<br><br>Inputs: {ins}<br>Outputs: {outs}<br><br>"
            "To change it, edit the group in QNodes and save it to the library again.<br>"
            f"<i>{self.entry.path}</i>"
        )

    def icon(self):
        from ..ui.graphbar import plugin_icon

        return plugin_icon()

    def initAlgorithm(self, config=None) -> None:  # noqa: N802
        taken = {s.name for s in self.entry.inputs}
        for sdef in self.entry.inputs:
            self.addParameter(parameter_for(sdef))
        for sdef in self.entry.outputs:
            name = sdef.name if sdef.name not in taken else f"{sdef.name}_out"
            taken.add(name)
            self.outputs_map[sdef.name] = name
            is_destination, item = output_for(sdef, name)
            if is_destination:
                self.addParameter(item)
            else:
                self.addOutput(item)

    # ---- running ----
    def _value(self, sdef: SocketDef, parameters, context):
        name = sdef.name
        if sdef.type == T.VECTOR:
            return self.parameterAsVectorLayer(parameters, name, context)
        if sdef.type in (T.RASTER, T.POINTCLOUD, T.MESH):
            return self.parameterAsLayer(parameters, name, context)
        choices = _choice_values(sdef)
        if choices:
            if sdef.meta.get("multiple"):
                indexes = self.parameterAsEnums(parameters, name, context)
                return [choices[i] for i in indexes] if isinstance(sdef.default, list) else indexes
            index = self.parameterAsEnum(parameters, name, context)
            return choices[index] if isinstance(sdef.default, str) else index
        if sdef.type == T.INTEGER:
            return self.parameterAsInt(parameters, name, context)
        if sdef.type == T.NUMBER:
            return self.parameterAsDouble(parameters, name, context)
        if sdef.type == T.BOOL:
            return self.parameterAsBool(parameters, name, context)
        if sdef.type == T.CRS:
            crs = self.parameterAsCrs(parameters, name, context)
            return crs.authid() or crs.toWkt() if crs.isValid() else None
        if sdef.type == T.EXTENT:
            value = parameters.get(name)
            return None if value in (None, "") else str(value)
        if sdef.type == T.FILE:
            return self.parameterAsFile(parameters, name, context)
        if sdef.type == T.FIELD:
            return self.parameterAsExpression(parameters, name, context) or None
        return self.parameterAsString(parameters, name, context)

    def prepareAlgorithm(self, parameters, context, feedback) -> bool:  # noqa: N802
        """Main thread: the graph, the parameter values and copies of their layers."""
        registry = self.registry_source()
        root = Graph(registry)
        gid = grouplib.add_to_graph(root, self.entry)
        node = root.add_node(nodegroups.GROUP_PREFIX + gid, id="tool")
        values: dict[str, Any] = {}
        for sdef in self.entry.inputs:
            value = self._value(sdef, parameters, context)
            if value is None:
                continue  # not set: the group's own default applies
            if isinstance(value, QgsMapLayer):  # a copy the worker can own
                copy = runtime.copy_layer(value)
                if copy is None:
                    raise QgsProcessingException(f"cannot read the layer of “{sdef.display_name}”")
                copy.moveToThread(None)
                value = copy
            values[sdef.name] = value
            pid = f"param_{sdef.name}"
            root.nodes[pid] = Node(type_id=PARAM_TYPE, id=pid, values={"key": sdef.name})
            root.links.append(Link(pid, "value", node.id, sdef.name))
        flat = nodegroups.flatten(root)
        missing = sorted(
            {
                n.type_id
                for n in flat.graph.nodes.values()
                if n.type_id != PARAM_TYPE and n.type_id not in registry
            }
        )
        if missing:
            raise QgsProcessingException(
                "this group needs node types that are not installed: " + ", ".join(missing)
            )
        sources = {o.name: flat.source(node.id, o.name) for o in self.entry.outputs}
        targets = sorted(
            {src for src, _ in sources.values() if src in flat.graph.nodes}
            | {n for n in flat.graph.output_nodes() if flat.graph.nodes[n].type_id != VIEWER}
        )
        resources = runtime.prepare_resources(
            flat.graph, flat.graph.topological_order(targets) if targets else []
        )
        resources[runtime.TRANSFORM_KEY] = context.transformContext()
        resources.setdefault(runtime.LAYER_KEY, {}).update(
            {f"param:{k}": v for k, v in values.items() if hasattr(v, "moveToThread")}
        )
        self._run = {
            "graph": flat.graph,
            "values": values,
            "sources": sources,
            "targets": targets,
            "resources": resources,
            "engine": Engine(_ToolRegistry(registry, values)),
        }
        return True

    def processAlgorithm(self, parameters, context, feedback) -> dict[str, Any]:  # noqa: N802
        run = self._run
        engine: Engine = run["engine"]
        results: dict = {}
        try:
            results = engine.evaluate(
                run["graph"],
                run["targets"] or None,
                RunMode.FULL,
                None,
                feedback,
                resources=run["resources"],
                input_hook=runtime.adopt,
            )
            if feedback is not None and feedback.isCanceled():
                return {}
            errors = [
                f"{nid}: {r.error}"
                for nid, r in results.items()
                if r.status in (Status.ERROR, Status.UNAVAILABLE)
            ]
            if errors:
                raise QgsProcessingException("; ".join(errors))
            out: dict[str, Any] = {}
            for sdef in self.entry.outputs:
                name = self.outputs_map[sdef.name]
                src, socket = run["sources"][sdef.name]
                result = results.get(src)
                value = result.outputs.get(socket) if result is not None and result.has_outputs else None
                if value is None:
                    raise QgsProcessingException(f"the group gave nothing for “{sdef.display_name}”")
                out[name] = self._write(sdef, name, value, parameters, context, feedback)
            return out
        finally:
            runtime.release(engine, results, run["resources"])

    def _write(self, sdef: SocketDef, name: str, value, parameters, context, feedback):
        if sdef.type == T.VECTOR and isinstance(value, QgsVectorLayer):
            path = self.parameterAsOutputLayer(parameters, name, context)
            options = QgsVectorFileWriter.SaveVectorOptions()
            ext = os.path.splitext(path)[1].lstrip(".")
            options.driverName = QgsVectorFileWriter.driverForExtension(ext) or "GPKG"
            options.layerName = os.path.splitext(os.path.basename(path))[0]
            options.fileEncoding = "UTF-8"
            options.feedback = feedback
            result = QgsVectorFileWriter.writeAsVectorFormatV3(
                value, path, context.transformContext(), options
            )
            if result[0] != QgsVectorFileWriter.WriterError.NoError:
                raise QgsProcessingException(f"could not write {path}: {result[1]}")
            return path
        if sdef.type == T.RASTER and isinstance(value, QgsRasterLayer):
            from osgeo import gdal

            path = self.parameterAsOutputLayer(parameters, name, context)
            ext = os.path.splitext(path)[1].lstrip(".")
            driver = QgsRasterFileWriter.driverForExtension(ext) or "GTiff"
            gdal.ErrorReset()
            if gdal.Translate(path, value.source(), options=gdal.TranslateOptions(format=driver)) is None:
                raise QgsProcessingException(f"could not write {path}: {gdal.GetLastErrorMsg()}")
            return path
        if sdef.type in (T.NUMBER, T.INTEGER, T.BOOL):
            return value
        if hasattr(value, "source"):
            return value.source()
        return str(value)

    def postProcessAlgorithm(self, context, feedback) -> dict[str, Any]:  # noqa: N802
        """Main thread: free the layers the run made and the parameter copies."""
        run, self._run = self._run, {}
        if run:
            runtime.free_resources(run["resources"])
            runtime.dispose(run["engine"])
        return {}


class QNodesProvider(QgsProcessingProvider):
    """Processing Toolbox › QNodes: every group of the group library."""

    def __init__(self, registry_source: Callable[[], Any]) -> None:
        super().__init__()
        self.registry_source = registry_source

    def id(self) -> str:
        return PROVIDER_ID

    def name(self) -> str:
        return "QNodes"

    def longName(self) -> str:  # noqa: N802
        return "QNodes node groups"

    def icon(self):
        from ..ui.graphbar import plugin_icon

        return plugin_icon()

    def loadAlgorithms(self) -> None:  # noqa: N802
        taken: set[str] = set()
        for entry in grouplib.current().entries():
            name = tool_name(entry, taken)
            taken.add(name)
            self.addAlgorithm(GroupAlgorithm(entry, name, self.registry_source))
