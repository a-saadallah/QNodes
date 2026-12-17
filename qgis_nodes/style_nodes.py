"""Style and Labels nodes: how a layer looks on the map and in exported files.

Both pass their input layer on with a style (symbology or labels) and never
change its data, so a style change only re-runs these nodes and the Viewer.
The style is edited in QGIS's own layer properties dialog (ui/style_editor.py)
and stored in the node as {"qml": <style XML>, "summary": <short text>}.
"""

from __future__ import annotations

from typing import Any

from qgis.core import QgsMapLayer

from ..core.registry import NodeContext, NodeRegistry, NodeType
from ..core.sockets import SocketDef, SocketType
from . import styling
from .quick_styles import QUICK_STYLE_TYPES

T = SocketType
STYLE_TYPE_ID = "qnodes.style"
LABELS_TYPE_ID = "qnodes.labels"
STYLE_TYPES = (STYLE_TYPE_ID, LABELS_TYPE_ID, *QUICK_STYLE_TYPES)  # nodes that only change the look


def stored_xml(value: Any) -> str:
    return value.get("qml", "") if isinstance(value, dict) else ""


def _layer(inp: dict[str, Any]) -> QgsMapLayer:
    layer = inp.get("layer")
    if not isinstance(layer, QgsMapLayer):
        raise TypeError("connect a layer to style it")
    return layer


def _style(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    layer = _layer(inp)
    path = inp.get("file")
    xml = styling.read_style_file(path) if path else stored_xml(inp.get("style"))
    if not xml:
        return {"layer": layer}  # nothing chosen yet: unchanged
    categories = styling.SYMBOLOGY | (styling.LABELING if styling.labels_enabled(xml) else 0)
    out = styling.styled_copy(layer)
    styling.apply_style(out, xml, categories)
    return {"layer": out}


def _labels(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    layer = _layer(inp)
    xml = stored_xml(inp.get("labels"))
    if not xml:
        return {"layer": layer}
    out = styling.styled_copy(layer)
    styling.apply_style(out, xml, styling.LABELING)
    return {"layer": out}


def register(registry: NodeRegistry) -> None:
    registry.register(
        NodeType(
            id=STYLE_TYPE_ID,
            label="Style",
            category="Style",
            description=(
                "Symbology of the layer: colours, symbols, classes, raster colour ramps. "
                "Click the style field (or double-click the node) to edit it in QGIS's style dialog. "
                "A style file (.qml/.sld), when set, is used instead and re-read on every run."
            ),
            inputs=[
                SocketDef("layer", T.ANY),
                SocketDef(
                    "style",
                    T.STRING,
                    label="Edit style…",
                    optional=True,
                    meta={"widget": "style", "no_socket": True},
                ),
                SocketDef(
                    "file",
                    T.FILE,
                    label="Style file",
                    optional=True,
                    meta={"widget": "open_file", "filter": "QGIS styles (*.qml *.sld)", "advanced": True},
                ),
            ],
            outputs=[SocketDef("layer", T.ANY)],
            compute=_style,
        )
    )
    registry.register(
        NodeType(
            id=LABELS_TYPE_ID,
            label="Labels",
            category="Style",
            description=(
                "Labels of a vector layer: text from a field or expression, font, buffer, placement, "
                "scale range, rules. Click the labels field (or double-click the node) to edit them "
                "in QGIS's labels dialog."
            ),
            inputs=[
                SocketDef("layer", T.VECTOR),
                SocketDef(
                    "labels",
                    T.STRING,
                    label="Edit labels…",
                    optional=True,
                    meta={"widget": "labels", "no_socket": True},
                ),
            ],
            outputs=[SocketDef("layer", T.VECTOR)],
            compute=_labels,
        )
    )
