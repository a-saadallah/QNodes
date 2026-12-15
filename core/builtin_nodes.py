"""Simple value and math nodes that need no QGIS."""

from __future__ import annotations

import math
import operator

from .registry import NodeRegistry, NodeType
from .sockets import SocketDef, SocketType

T = SocketType

_MATH_OPS = {
    "add": operator.add,
    "subtract": operator.sub,
    "multiply": operator.mul,
    "divide": operator.truediv,
    "power": operator.pow,
    "minimum": min,
    "maximum": max,
}


def _value_node(type_id: str, label: str, stype: SocketType, default) -> NodeType:
    return NodeType(
        id=type_id,
        label=label,
        category="Input / Value",
        inputs=[SocketDef("value", stype, default=default)],
        outputs=[SocketDef("value", stype)],
        compute=lambda ctx, inp: {"value": inp["value"]},
    )


def _math(ctx, inp):
    op = _MATH_OPS[inp["operation"]]
    return {"value": op(inp["a"], inp["b"])}


def register(registry: NodeRegistry) -> None:
    registry.register(_value_node("qnodes.number", "Number", T.NUMBER, 0.0))
    registry.register(_value_node("qnodes.integer", "Integer", T.INTEGER, 0))
    registry.register(_value_node("qnodes.bool", "Boolean", T.BOOL, False))
    registry.register(_value_node("qnodes.string", "String", T.STRING, ""))
    registry.register(
        NodeType(
            id="qnodes.math",
            label="Math",
            category="Utilities / Math",
            inputs=[
                SocketDef("a", T.NUMBER, default=0.0),
                SocketDef("b", T.NUMBER, default=0.0),
                SocketDef("operation", T.STRING, default="add", meta={"choices": list(_MATH_OPS)}),
            ],
            outputs=[SocketDef("value", T.NUMBER)],
            compute=_math,
        )
    )
    registry.register(
        NodeType(
            id="qnodes.sqrt",
            label="Square Root",
            category="Utilities / Math",
            inputs=[SocketDef("value", T.NUMBER, default=0.0)],
            outputs=[SocketDef("value", T.NUMBER)],
            compute=lambda ctx, inp: {"value": math.sqrt(inp["value"])},
        )
    )
