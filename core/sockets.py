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
    PIPELINE = "pipeline"  # PDAL stages to run on a point cloud (core/pdalpipe.py)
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
    # a point cloud (layer or file) starts a PDAL pipeline
    (SocketType.POINTCLOUD, SocketType.PIPELINE),
    (SocketType.FILE, SocketType.PIPELINE),
    # Processing accepts a layer wherever it wants an extent or a CRS: use the layer's.
    *(
        (layer, target)
        for layer in (SocketType.VECTOR, SocketType.RASTER, SocketType.POINTCLOUD, SocketType.MESH)
        for target in (SocketType.EXTENT, SocketType.CRS)
    ),
}


def can_connect(src: SocketType, dst: SocketType) -> bool:
    if src == dst or SocketType.ANY in (src, dst):
        return True
    return (src, dst) in IMPLICIT_CONVERSIONS


def can_link(src: SocketDef, dst: SocketDef) -> bool:
    """Socket-level check: types, plus extra types an input accepts (meta "accepts"),
    e.g. a data-defined number that also takes an expression."""
    if dst.meta.get("no_socket"):
        return False
    if can_connect(src.type, dst.type):
        return True
    return any(can_connect(src.type, SocketType(a)) for a in dst.meta.get("accepts", ()))


@dataclass(frozen=True)
class SocketDef:
    """Declares one input or output socket of a node type."""

    name: str
    type: SocketType
    label: str | None = None
    default: Any = None
    optional: bool = False
    # Free-form hints for the UI / runtime (min, max, choices, formats, ...).
    # "multi": True makes an input take any number of links (a list, in link order).
    meta: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    @property
    def display_name(self) -> str:
        return self.label or self.name.replace("_", " ").title()

    @property
    def multi(self) -> bool:
        return bool(self.meta.get("multi"))
