"""Formatting and parsing of node input values (used by the editor's fields)."""

from __future__ import annotations

import ast
import math
import operator
from typing import Any

from .sockets import SocketDef, SocketType

_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
    ast.FloorDiv: operator.floordiv,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_NAMES = {"pi": math.pi, "e": math.e}
_FUNCS = {"sqrt": math.sqrt, "abs": abs, "round": round, "min": min, "max": max}


def parse_number(text: str) -> float:
    """A number or a small arithmetic expression ("2*5", "1/3", "sqrt(2)", "pi").

    Evaluated from the syntax tree, never with eval(), so nothing else can run.
    """
    text = text.strip().replace(",", ".") if text.count(",") == 1 and "." not in text else text.strip()

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            left, right = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError("exponent too large")
            return _BINOPS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Name) and node.id in _NAMES:
            return _NAMES[node.id]
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCS
            and not node.keywords
        ):
            return _FUNCS[node.func.id](*(ev(a) for a in node.args))
        raise ValueError(f"not a number: {text!r}")

    if len(text) > 200:
        raise ValueError("expression too long")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        raise ValueError(f"not a number: {text!r}") from None
    return float(ev(tree))


def clamp(sdef: SocketDef, value: float) -> float:
    lo, hi = sdef.meta.get("min"), sdef.meta.get("max")
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


def coerce(sdef: SocketDef, text: str) -> Any:
    """Turn what the user typed into a value for this socket. Raises ValueError."""
    if sdef.meta.get("multiple"):
        parts = [p.strip() for p in text.split(",") if p.strip()]
        if sdef.type == SocketType.INTEGER or sdef.meta.get("widget") == "band":
            return [int(round(parse_number(p))) for p in parts]
        return parts if parts or not sdef.optional else None
    if sdef.type == SocketType.INTEGER:
        return int(round(clamp(sdef, parse_number(text))))
    if sdef.type == SocketType.NUMBER:
        return clamp(sdef, parse_number(text))
    if sdef.type == SocketType.BOOL:
        return text.strip().lower() in ("1", "true", "yes", "on")
    text = text.strip()
    return text if text or not sdef.optional else None


def format_number(value: Any, integer: bool = False) -> str:
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    if integer:
        return str(int(round(v)))
    if v != 0 and (abs(v) >= 1e7 or abs(v) < 1e-3):
        return f"{v:.3g}"
    return f"{v:.3f}"


# Marker key of QGIS values stored as JSON (see qgis_nodes/qvalues.py).
QGIS_VALUE_KEY = "$qgis"


def summarize(value: Any) -> str:
    """Short text for values that are not plain numbers or strings."""
    if isinstance(value, dict):
        kind = value.get(QGIS_VALUE_KEY)
        if kind == "property":
            expr = value.get("expression") or value.get("field")
            if expr:
                return f"ƒ {expr}"
            return "—" if value.get("value") is None else str(value["value"])
        if kind == "source":
            return summarize(value.get("source"))
        return "{…}"
    if isinstance(value, (list, tuple)):
        if not value:
            return "—"
        if all(isinstance(v, (str, int, float, bool)) for v in value):
            return ", ".join(str(v) for v in value)
        return f"{len(value)} item{'s' if len(value) != 1 else ''}"
    return "" if value is None else str(value)


def format_value(sdef: SocketDef, value: Any) -> str:
    if sdef.meta.get("widget") in ("style", "labels"):  # {"qml": ..., "summary": ...}
        return str(value.get("summary") or "Custom") if isinstance(value, dict) and value.get("qml") else ""
    if sdef.meta.get("widget") == "export":  # settings from QGIS's "Save as" dialog
        return (
            str(value.get("summary") or "Custom") if isinstance(value, dict) and value.get("driver") else ""
        )
    if isinstance(value, (dict, list, tuple)) and not (
        sdef.meta.get("choices") and isinstance(value, (list, tuple))
    ):
        return summarize(value)
    choices = sdef.meta.get("choices")
    if choices and isinstance(value, (list, tuple)):
        return summarize(
            [format_value(SocketDef(sdef.name, sdef.type, meta={"choices": choices}), v) for v in value]
        )
    if choices:
        try:
            return str(choices[int(value)]) if not isinstance(value, str) else value
        except (TypeError, ValueError, IndexError):
            return "—"
    if sdef.type == SocketType.INTEGER:
        return format_number(value, integer=True)
    if sdef.type == SocketType.NUMBER:
        return format_number(value)
    if sdef.type == SocketType.BOOL:
        return "on" if value else "off"
    return "" if value is None else str(value)


def drag_step(sdef: SocketDef, start: Any) -> float:
    """Value change per drag unit, scaled to the size of the value."""
    if sdef.type == SocketType.INTEGER:
        return 1.0
    try:
        mag = abs(float(start))
    except (TypeError, ValueError):
        mag = 0.0
    if mag == 0:
        return 0.01
    return 10 ** math.floor(math.log10(mag)) / 10
