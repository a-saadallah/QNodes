"""Colours and sizes for the node editor (dark theme, Blender-like)."""

from __future__ import annotations

from qgis.PyQt.QtGui import QColor, QFont

from ..core.sockets import SocketType

T = SocketType

# ---- canvas -------------------------------------------------------------------
BACKGROUND = QColor("#1d1d1d")
GRID_DOT = QColor("#2e2e2e")
GRID_DOT_MAJOR = QColor("#3a3a3a")
GRID_STEP = 24
GRID_MAJOR_EVERY = 5

# ---- nodes --------------------------------------------------------------------
NODE_BODY = QColor("#303030")
NODE_BODY_MUTED = QColor("#262626")
NODE_BORDER = QColor("#141414")
NODE_SELECTED = QColor("#ffffff")
NODE_ACTIVE = QColor("#ffaa40")
NODE_TEXT = QColor("#e6e6e6")
NODE_TEXT_DIM = QColor("#9a9a9a")
NODE_RADIUS = 6.0
NODE_WIDTH = 190.0
NODE_WIDTH_MAX = 270.0  # long labels are elided beyond this
HEADER_HEIGHT = 26.0
ROW_HEIGHT = 24.0
ROW_PAD = 8.0
BOTTOM_PAD = 6.0

FIELD_BG = QColor("#545454")
FIELD_BG_HOVER = QColor("#656565")
FIELD_BG_DARK = QColor("#222222")
FIELD_TEXT = QColor("#ececec")
FIELD_RADIUS = 4.0
FIELD_HEIGHT = 19.0
ACCENT = QColor("#4772b3")  # checkbox on / editing highlight

SOCKET_RADIUS = 5.5
SOCKET_BORDER = QColor("#101010")
LINK_WIDTH = 2.2
LINK_WIDTH_SELECTED = 3.2
LINK_SELECTED = QColor("#ffffff")
LINK_INVALID = QColor("#c03030")

# Header colour per category (first matching prefix wins).
HEADER_COLORS: list[tuple[str, QColor]] = [
    ("Input", QColor("#83314a")),
    ("Output", QColor("#5a3a3a")),
    ("Utilities", QColor("#3c4a5e")),
    ("Point Cloud", QColor("#33507a")),
    ("Remote Sensing", QColor("#6b4a1d")),
    ("External", QColor("#5a3a7a")),
    ("Processing / GDAL", QColor("#6b4a1d")),
    ("Processing / PDAL", QColor("#33507a")),
    ("Processing / GRASS", QColor("#4e5a2a")),
    ("Processing", QColor("#1f6658")),
]
HEADER_DEFAULT = QColor("#3a3a3a")
HEADER_VIEWER = QColor("#4a4a4a")
HEADER_MISSING = QColor("#7a1f1f")

# Socket colour per type. FIELD sockets are drawn as diamonds (as in Blender).
SOCKET_COLORS: dict[SocketType, QColor] = {
    T.VECTOR: QColor("#00d6a3"),
    T.RASTER: QColor("#e3a33a"),
    T.POINTCLOUD: QColor("#6d8cff"),
    T.MESH: QColor("#b07ad6"),
    T.NUMBER: QColor("#a1a1a1"),
    T.INTEGER: QColor("#5e9c63"),
    T.BOOL: QColor("#cca6d6"),
    T.STRING: QColor("#70b2ff"),
    T.FIELD: QColor("#a1a1a1"),
    T.CRS: QColor("#d6c27a"),
    T.EXTENT: QColor("#d67ab8"),
    T.FILE: QColor("#d9d9d9"),
    T.ANY: QColor("#ffffff"),
}

# ---- status badges ------------------------------------------------------------
STATUS_COLORS = {
    "ok": QColor("#5fbf5f"),
    "cached": QColor("#3f7f3f"),
    "blocked": QColor("#e0a030"),
    "skipped": QColor("#707070"),
    "error": QColor("#e04545"),
    "unavailable": QColor("#e04545"),
    "canceled": QColor("#707070"),
    "running": QColor("#4f8fe0"),
}
PREVIEW_TAG = QColor("#e0a030")


def header_color(category: str, type_id: str = "") -> QColor:
    if type_id == "qnodes.viewer":
        return HEADER_VIEWER
    for prefix, color in HEADER_COLORS:
        if category.startswith(prefix):
            return color
    return HEADER_DEFAULT


def socket_color(stype: SocketType) -> QColor:
    return SOCKET_COLORS.get(stype, SOCKET_COLORS[T.ANY])


def ui_font(point_size: float = 8.5, bold: bool = False) -> QFont:
    f = QFont()
    f.setPointSizeF(point_size)
    f.setBold(bold)
    return f
