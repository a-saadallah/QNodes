"""Which nodes of a graph need the user's trust before they run.

A graph file can never name a program (see docs/DESIGN.md), but a graph made by
someone else can still use what is installed here: external tools, Processing
algorithms that change data in place, talk to databases or download from the
internet, local Processing scripts and models, and Export writing to a path it
chooses. Graphs from a project or a .qgn file are asked about once before such
nodes run; the answer is remembered per graph content (fingerprint), so any
change to those nodes asks again.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from .graph import Graph
from .registry import NodeRegistry

EXPORT_TYPE_ID = "qnodes.export"

# Processing algorithm ids, matched exactly or by a part of the id.
_IN_PLACE = {
    "native:truncatetable": "deletes all features of its input layer, in the layer's own file",
    "qgis:truncatetable": "deletes all features of its input layer, in the layer's own file",
    "native:repairshapefile": "changes the input shapefile on disk",
    "qgis:repairshapefile": "changes the input shapefile on disk",
    "gdal:assignprojection": "writes a CRS into the input raster file",
    "native:definecurrentprojection": "writes a .prj file next to the input shapefile",
    "qgis:definecurrentprojection": "writes a .prj file next to the input shapefile",
    "native:setprojectvariable": "changes a variable of your QGIS project",
    "native:loadlayer": "adds a layer to your QGIS project",
    "native:uploadgpsdata": "sends data to a GPS device",
}
_PYTHON = {"qgis:advancedpythonfieldcalculator"}  # Python code stored in the graph
_DOWNLOAD = {"native:filedownloader", "qgis:filedownloader", "native:httprequest"}
_DATABASE_PARTS = ("postgis", "spatialite", "importinto", "importvectorinto", "executesql", "sqlite")
_HARMLESS_SQL = {"native:executesql", "qgis:executesql"}  # virtual layers: works on copies in memory


@dataclass(frozen=True)
class Risk:
    node_id: str
    node_name: str
    what: str  # what the node will do, in plain words


def _value_text(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= 120 else text[:117] + "…"


def node_risk(
    type_id: str,
    values: dict[str, Any],
    manifests: dict[str, Any],
    python_nodes: dict[str, str] | None = None,
) -> str:
    """Plain-words description of what needs trust for one node ("" when nothing does)."""
    if python_nodes and type_id in python_nodes:
        return f"runs a Python node installed on this computer ({python_nodes[type_id]})"
    if type_id in manifests:
        manifest = manifests[type_id]
        return f"runs the external program of '{getattr(manifest, 'label', type_id)}'"
    if type_id == EXPORT_TYPE_ID:
        settings = values.get("settings") if isinstance(values.get("settings"), dict) else {}
        path = values.get("path") or settings.get("path") or ""
        return f"writes a file: {_value_text(path)}" if path else ""
    lower = type_id.lower()
    if lower in _IN_PLACE:
        return _IN_PLACE[lower]
    if lower in _PYTHON:
        code = "\n".join(str(values.get(k) or "") for k in ("GLOBAL", "FORMULA")).strip()
        return f"runs Python code stored in the graph: {_value_text(code)}" if code else "runs Python code"
    if lower in _DOWNLOAD:
        url = values.get("URL") or values.get("url") or ""
        return f"downloads from the internet: {_value_text(url)}" if url else "downloads from the internet"
    provider = lower.split(":", 1)[0] if ":" in lower else ""
    if provider == "script":
        return "runs a Processing script installed on this computer"
    if provider == "model":
        return "runs a Processing model installed on this computer"
    if lower not in _HARMLESS_SQL and any(part in lower for part in _DATABASE_PARTS):
        sql = values.get("SQL") or values.get("sql")
        return f"works on a database: {_value_text(sql)}" if sql else "works on a database (may change it)"
    return ""


def risks(graph: Graph, registry: NodeRegistry, node_ids: list[str] | None = None) -> list[Risk]:
    """The nodes among `node_ids` (default: all) that need trust, in graph order."""
    manifests = getattr(registry, "manifests", {}) or {}
    python_nodes = getattr(registry, "python_nodes", {}) or {}
    out = []
    for nid in node_ids if node_ids is not None else list(graph.nodes):
        node = graph.nodes.get(nid)
        if node is None or node.muted:
            continue
        what = node_risk(node.type_id, node.values, manifests, python_nodes)
        if what:
            label = registry.get(node.type_id).label if node.type_id in registry else node.type_id
            out.append(Risk(nid, node.label or label, what))
    return out


def fingerprint(graph: Graph, found: list[Risk]) -> str:
    """Identifies the risky part of a graph: those nodes, their types and their values."""
    parts = sorted(
        (
            graph.nodes[r.node_id].type_id,
            json.dumps(graph.nodes[r.node_id].values, sort_keys=True, default=str),
        )
        for r in found
    )
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


MAX_REMEMBERED = 500


def remember(trusted: list[str], print_: str) -> list[str]:
    """The trusted fingerprints with `print_` added (newest last, oldest dropped)."""
    kept = [p for p in trusted if p != print_]
    kept.append(print_)
    return kept[-MAX_REMEMBERED:]
