"""Field nodes: per-feature values (attributes, geometry, math, comparisons) built as one QGIS
expression.

A field node does not touch data. It outputs expression text (`Expr`), and the nodes after it
combine that text, so a chain such as Attribute -> Math -> Compare becomes a single expression
like ``("pop" / $area) > 100``. Wherever the chain ends, QGIS evaluates it per feature in one go:
an expression parameter (Extract by expression, Field calculator, Geometry by expression), or a
data-defined value (a per-feature Buffer distance, ...).

Pure Python, no QGIS: the text is built here and can be shown on the node before any run.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from .registry import NodeRegistry, NodeType
from .sockets import SocketDef, SocketType

T = SocketType
CATEGORY = "Field"
OUT = "field"


class Expr(str):
    """Expression text made by a field node (as opposed to a plain text value)."""


# ---- building expression text ------------------------------------------------------------------


def quote_name(name: str) -> str:
    """A field name as a column reference: "my field"."""
    return '"' + str(name).replace('"', '""') + '"'


def quote_text(text: str) -> str:
    """A text value as a string literal: 'it''s'."""
    return "'" + str(text).replace("'", "''") + "'"


_SIMPLE = re.compile(
    r"""^(?:
        "(?:[^"]|"")*"             # "field"
      | '(?:[^']|'')*'             # 'text'
      | @?\$?[A-Za-z_][A-Za-z0-9_]*  # $area, @var, NULL, TRUE
      | -?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?  # 12, -3.5, 1e-05
      | …                          # not known before a run (previews only)
    )$""",
    re.VERBOSE,
)


def _closes_at_end(text: str, start: int) -> bool:
    """Does the bracket at `start` close at the very end (quotes respected)?"""
    depth, quote = 0, ""
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = ""  # a doubled quote reopens on the next character: same result
            continue
        if ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i == len(text) - 1
    return False


def is_atom(text: str) -> bool:
    """Text that needs no brackets around it inside a larger expression."""
    text = text.strip()
    if _SIMPLE.match(text):
        return True
    m = re.match(r"^[A-Za-z_][A-Za-z0-9_]*\(", text)  # a function call: name(...)
    if m:
        return _closes_at_end(text, m.end() - 1)
    return text.startswith("(") and _closes_at_end(text, 0)


def literal(value: Any) -> str:
    """Any input value as expression text."""
    if isinstance(value, Expr):
        return str(value).strip() or "NULL"
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return "NULL"
        return repr(value) if value != int(value) or abs(value) >= 1e15 else str(int(value))
    if isinstance(value, (list, tuple)):
        return "array(" + ", ".join(literal(v) for v in value) + ")"
    return quote_text(str(value))


def term(value: Any) -> str:
    """An input as an operand: bracketed unless it is a single term."""
    text = literal(value)
    return text if is_atom(text) else f"({text})"


# ---- the nodes ---------------------------------------------------------------------------------

GEOMETRY = {
    "area": "$area",
    "length": "$length",
    "perimeter": "$perimeter",
    "x": "$x",
    "y": "$y",
    "centroid x": "x(centroid($geometry))",
    "centroid y": "y(centroid($geometry))",
    "vertices": "num_points($geometry)",
    "parts": "num_geometries($geometry)",
    "feature id": "$id",
    "geometry as text (WKT)": "geom_to_wkt($geometry)",
}

BINARY = {"add": "+", "subtract": "-", "multiply": "*", "divide": "/", "power": "^", "modulo": "%"}
FUNCTIONS_2 = {"minimum": "min", "maximum": "max", "round": "round"}  # round(a, b decimals)
FUNCTIONS_1 = {
    "absolute": "abs",
    "floor": "floor",
    "ceil": "ceil",
    "square root": "sqrt",
    "ln": "ln",
    "log10": "log10",
}
MATH = [*BINARY, *FUNCTIONS_2, *FUNCTIONS_1]

COMPARE = {"=": "=", "≠": "<>", "<": "<", "≤": "<=", ">": ">", "≥": ">="}
COMPARE_MORE = ["is empty (NULL)", "is not empty", "contains (text)"]
LOGIC = ["and", "or", "not (A)", "A and not B"]


def _attribute(ctx, inp) -> dict:
    return {OUT: Expr(quote_name(inp["name"]))}


def _geometry(ctx, inp) -> dict:
    return {OUT: Expr(GEOMETRY.get(inp["property"], "$area"))}


def _math(ctx, inp) -> dict:
    op, a, b = inp["operation"], inp["a"], inp["b"]
    if op in BINARY:
        return {OUT: Expr(f"{term(a)} {BINARY[op]} {term(b)}")}
    if op in FUNCTIONS_2:
        return {OUT: Expr(f"{FUNCTIONS_2[op]}({literal(a)}, {literal(b)})")}
    return {OUT: Expr(f"{FUNCTIONS_1.get(op, 'abs')}({literal(a)})")}


def _compare(ctx, inp) -> dict:
    op, a, b = inp["operation"], inp["a"], inp["b"]
    if op == "is empty (NULL)":
        return {OUT: Expr(f"{term(a)} IS NULL")}
    if op == "is not empty":
        return {OUT: Expr(f"{term(a)} IS NOT NULL")}
    if op == "contains (text)":
        return {OUT: Expr(f"strpos(to_string({literal(a)}), to_string({literal(b)})) > 0")}
    return {OUT: Expr(f"{term(a)} {COMPARE.get(op, '=')} {term(b)}")}


def _logic(ctx, inp) -> dict:
    op, a, b = inp["operation"], inp["a"], inp["b"]
    if op == "not (A)":
        return {OUT: Expr(f"NOT {term(a)}")}
    if op == "A and not B":
        return {OUT: Expr(f"{term(a)} AND NOT {term(b)}")}
    return {OUT: Expr(f"{term(a)} {'OR' if op == 'or' else 'AND'} {term(b)}")}


def _switch(ctx, inp) -> dict:
    return {
        OUT: Expr(f"if({literal(inp['condition'])}, {literal(inp['if_true'])}, {literal(inp['if_false'])})")
    }


_SLOT = re.compile(r"\{([abc])\}")


def _expression(ctx, inp) -> dict:
    text = str(inp.get("expression") or "")
    return {OUT: Expr(_SLOT.sub(lambda m: term(inp.get(m.group(1))), text).strip())}


def _input(
    name: str, label: str, stype: SocketType, default: Any = None, optional: bool = False
) -> SocketDef:
    """A field node input: a value typed in the node, or a link from a field node (or a value)."""
    accepts = {T.NUMBER: ["field", "string"], T.BOOL: ["field"]}.get(stype, ["field"])
    return SocketDef(name, stype, label=label, default=default, optional=optional, meta={"accepts": accepts})


def node_types() -> list[NodeType]:
    field_out = [SocketDef(OUT, T.FIELD, label="Field")]
    return [
        NodeType(
            "qnodes.field_attribute",
            "Attribute",
            CATEGORY,
            [
                SocketDef(
                    "name", T.STRING, label="Field", default="", meta={"widget": "field", "downstream": True}
                )
            ],
            field_out,
            _attribute,
            description="The value of an attribute (field) of each feature. Click the name to pick from the "
            "fields of the layer the expression is used on.",
        ),
        NodeType(
            "qnodes.field_geometry",
            "Geometry Value",
            CATEGORY,
            [
                SocketDef(
                    "property", T.STRING, label="Value", default="area", meta={"choices": list(GEOMETRY)}
                )
            ],
            field_out,
            _geometry,
            description="A value of each feature's geometry: area, length, coordinates, number of vertices, "
            "... Area and length follow the project's measurement settings.",
        ),
        NodeType(
            "qnodes.field_math",
            "Field Math",
            CATEGORY,
            [
                _input("a", "A", T.NUMBER, 0.0),
                _input("b", "B", T.NUMBER, 0.0),
                SocketDef(
                    "operation", T.STRING, label="Operation", default="multiply", meta={"choices": MATH}
                ),
            ],
            field_out,
            _math,
            description="Per-feature math on fields and numbers. Round: B is the number of decimals; "
            "one-input operations use A.",
        ),
        NodeType(
            "qnodes.field_compare",
            "Compare",
            CATEGORY,
            [
                _input("a", "A", T.NUMBER, 0.0),
                _input("b", "B", T.NUMBER, 0.0),
                SocketDef(
                    "operation",
                    T.STRING,
                    label="Test",
                    default=">",
                    meta={"choices": [*COMPARE, *COMPARE_MORE]},
                ),
            ],
            field_out,
            _compare,
            description="True or false per feature. Link a String node into B to compare text.",
        ),
        NodeType(
            "qnodes.field_logic",
            "Logic",
            CATEGORY,
            [
                _input("a", "A", T.BOOL, True),
                _input("b", "B", T.BOOL, True),
                SocketDef("operation", T.STRING, label="Operation", default="and", meta={"choices": LOGIC}),
            ],
            field_out,
            _logic,
            description="Combine true / false fields: and, or, not.",
        ),
        NodeType(
            "qnodes.field_switch",
            "Switch",
            CATEGORY,
            [
                _input("condition", "Condition", T.BOOL, True),
                _input("if_true", "If true", T.NUMBER, 1.0),
                _input("if_false", "If false", T.NUMBER, 0.0),
            ],
            field_out,
            _switch,
            description="Per feature: one value where the condition holds, another where it does not.",
        ),
        NodeType(
            "qnodes.field_expression",
            "Expression",
            CATEGORY,
            [
                SocketDef(
                    "expression",
                    T.STRING,
                    label="Expression",
                    default="{a}",
                    meta={"widget": "expression", "downstream": True, "multiline": True},
                ),
                _input("a", "{a}", T.NUMBER, None, optional=True),
                _input("b", "{b}", T.NUMBER, None, optional=True),
                _input("c", "{c}", T.NUMBER, None, optional=True),
            ],
            field_out,
            _expression,
            description="Any QGIS expression. {a}, {b} and {c} stand for the inputs (fields or values).",
        ),
    ]


FIELD_TYPES = {t.id for t in node_types()}
VALUE_NODES = {"qnodes.number", "qnodes.integer", "qnodes.bool", "qnodes.string"}


def register(registry: NodeRegistry) -> None:
    for node_type in node_types():
        registry.register(node_type)


# ---- shown on the node: the expression, without running ------------------------------------------


def preview(graph, node_id: str, _depth: int = 0) -> str | None:
    """The expression a field node makes, from what is known before a run (values typed in nodes,
    other field and value nodes). Inputs from other nodes show as …. None: not a field node."""
    from .nodegroups import reroute_source

    node = graph.nodes.get(node_id)
    if node is None or node.type_id not in FIELD_TYPES or _depth > 50:
        return None
    node_type = graph.registry.get(node.type_id)
    inputs: dict[str, Any] = {}
    for sdef in node_type.inputs:
        links = graph.links_into(node_id, sdef.name)
        if not links:
            inputs[sdef.name] = node.values.get(sdef.name, sdef.default)
            continue
        src = reroute_source(graph, links[0].from_node, links[0].from_socket)
        src_node = graph.nodes.get(src[0]) if src else None
        if src_node is None:
            inputs[sdef.name] = None
        elif src_node.type_id in FIELD_TYPES:
            inputs[sdef.name] = Expr(preview(graph, src_node.id, _depth + 1) or "…")
        elif src_node.type_id in VALUE_NODES and not graph.incoming(src_node.id):
            inputs[sdef.name] = src_node.values.get("value")
        else:
            inputs[sdef.name] = Expr("…")
    if node.type_id == "qnodes.field_attribute" and not inputs.get("name"):
        return '"…"'
    try:
        return str(node_type.compute(None, inputs)[OUT])
    except Exception:  # noqa: BLE001 - only a preview
        return None


# ---- where the expression is used: shown under the formula ---------------------------------------


@dataclass(frozen=True)
class FieldUse:
    """The layers a field node's expression is evaluated on, and the fields it names that are
    missing there."""

    layers: tuple[str, ...] = ()  # names of the layers it is used on
    unknown: int = 0  # uses whose layer is only known after a preview run
    missing: tuple[tuple[str, str], ...] = ()  # (field, layer) not found

    def text(self) -> str:
        if self.missing:
            name, layer = self.missing[0]
            more = f"  (+{len(self.missing) - 1})" if len(self.missing) > 1 else ""
            return f'\u26a0  no "{name}" in {layer}{more}'
        if self.layers:
            return "on  " + ", ".join(self.layers) + ("  \u2026" if self.unknown else "")
        if self.unknown:
            return "on  \u2026 after a preview run"
        return "on  \u2014 not used yet"

    def tooltip(self) -> str:
        lines = []
        if self.layers:
            lines.append("Evaluated per feature of: " + ", ".join(self.layers))
        if self.unknown:
            lines.append("Some layers are only known after a preview run.")
        if not self.layers and not self.unknown:
            lines.append("Link it (directly or through other field nodes) into a node with a layer.")
        for name, layer in self.missing:
            lines.append(f'Field "{name}" is not in {layer}: that node will fail or get NULL.')
        return "<br>".join(lines)


def find_missing(names, layers) -> tuple[tuple[str, str], ...]:
    """(field, layer) for every named field a layer lacks. layers: [(layer name, field names, or
    None when not a vector layer)]. Field names compare without case, like QGIS expressions."""
    out = []
    for layer, have in layers:
        if have is None:
            continue
        lower = {f.lower() for f in have}
        out += [(n, layer) for n in names if n and n.lower() not in lower]
    return tuple(dict.fromkeys(out))
