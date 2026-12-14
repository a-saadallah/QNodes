"""Socket types and connection rules.

Pure Python: no QGIS imports, so it can be unit-tested anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class SocketType(str, Enum):
    VECTOR = "vector"
    RASTER = "raster"
    POINTCLOUD = "pointcloud"
    MESH = "mesh"
    NUMBER = "number"
    INTEGER = "integer"
    BOOL = "bool"
    STRING = "string"
    FIELD = "field"  # per-feature value, compiled to a QgsExpression
    CRS = "crs"
    EXTENT = "extent"
    FILE = "file"
    ANY = "any"


# (source, destination) pairs that connect without an explicit conversion node.
IMPLICIT_CONVERSIONS: set[tuple[SocketType, SocketType]] = {
    (SocketType.INTEGER, SocketType.NUMBER),
    (SocketType.BOOL, SocketType.INTEGER),
    (SocketType.BOOL, SocketType.NUMBER),
    (SocketType.NUMBER, SocketType.FIELD),
    (SocketType.INTEGER, SocketType.FIELD),
    (SocketType.BOOL, SocketType.FIELD),
    (SocketType.STRING, SocketType.FIELD),
    (SocketType.STRING, SocketType.FILE),
    (SocketType.FILE, SocketType.STRING),
}


def can_connect(src: SocketType, dst: SocketType) -> bool:
    if src == dst or SocketType.ANY in (src, dst):
        return True
    return (src, dst) in IMPLICIT_CONVERSIONS


@dataclass(frozen=True)
class SocketDef:
    """Declares one input or output socket of a node type."""

    name: str
    type: SocketType
    label: str | None = None
    default: Any = None
    optional: bool = False
    # Free-form hints for the UI / runtime (min, max, choices, formats, ...).
    meta: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    @property
    def display_name(self) -> str:
        return self.label or self.name.replace("_", " ").title()
