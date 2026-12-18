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
    ("Group", QColor("#2f5a2f")),  # node groups, Group Input / Group Output
    ("Field", QColor("#4b437a")),  # field nodes: per-feature values (core/fields.py)
    ("Input", QColor("#83314a")),
    ("Output", QColor("#5a3a3a")),
    ("Style", QColor("#7a3a6a")),
    ("Utilities", QColor("#3c4a5e")),
    ("Point Cloud", QColor("#33507a")),
    ("Remote Sensing", QColor("#6b4a1d")),
    ("External", QColor("#5a3a7a")),
    ("WhiteboxTools", QColor("#5a3a7a")),  # the WhiteboxTools node pack: external tools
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
    T.PIPELINE: QColor("#a7c4ff"),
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
FIELD_WARN = QColor("#f0a040")  # field node: a field the layer lacks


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


# ---- dock chrome (tabs, toolbar, status bar) ---------------------------------------
# Dark like the canvas, so the editor reads as one panel in light and dark QGIS themes.
# Scoped by object name: nothing leaks into QGIS or into dialogs opened from the dock.
DOCK_STATE_COLORS = {
    "idle": "#6a6a6a",
    "running": "#4772b3",
    "ok": "#5fa35f",
    "warning": "#d29b3a",
    "error": "#d05050",
}

DOCK_QSS = """
#QNodesRoot { background: #232323; }
#QNodesRoot QLabel { color: #b8b8b8; }
#QNodesRoot QSplitter::handle { background: #141414; }

#QNodesGraphBar { background: #1a1a1a; }
#QNodesGraphTabs::tab {
    background: #262626; color: #a0a0a0; border: none;
    padding: 5px 14px; margin-right: 2px; min-width: 60px;
    border-top-left-radius: 5px; border-top-right-radius: 5px;
}
#QNodesGraphTabs::tab:hover { background: #2f2f2f; color: #dddddd; }
#QNodesGraphTabs::tab:selected {
    background: #303030; color: #f0f0f0; border-top: 2px solid #4772b3; padding-top: 3px;
}
#QNodesGraphTabs QToolButton { background: #262626; border: none; color: #cccccc; }
#QNodesTabAdd, #QNodesGraphMenu {
    color: #c8c8c8; border: none; border-radius: 4px; padding: 3px 8px; font-weight: bold;
}
#QNodesTabAdd:hover, #QNodesGraphMenu:hover { background: #333333; }
#QNodesGraphMenu::menu-indicator { image: none; width: 0; }

#QNodesToolbar { background: #303030; border-bottom: 1px solid #1a1a1a; }
#QNodesToolbar QToolButton {
    color: #e0e0e0; background: #3d3d3d; border: 1px solid #2a2a2a;
    border-radius: 4px; padding: 3px 8px;
}
#QNodesToolbar QToolButton:hover { background: #4a4a4a; }
#QNodesToolbar QToolButton:pressed { background: #2c2c2c; }
#QNodesToolbar QToolButton:disabled { color: #6e6e6e; background: #333333; }
#QNodesToolbar QToolButton#QNodesRunPreview { background: #3f6299; border-color: #2c4670; }
#QNodesToolbar QToolButton#QNodesRunPreview:hover { background: #4b72b0; }
#QNodesToolbar QToolButton#QNodesLive:checked {
    background: #2f5a35; border-color: #234428; color: #ffffff;
}
#QNodesToolbar QToolButton#QNodesStop:enabled { background: #7a3333; border-color: #552222; }
#QNodesToolbar QToolButton#QNodesStop:enabled:hover { background: #8f3c3c; }
#QNodesToolbar QFrame#QNodesSep { background: #444444; max-width: 1px; min-width: 1px; margin: 3px 4px; }
#QNodesToolbar QComboBox, #QNodesToolbar QDoubleSpinBox {
    color: #e0e0e0; background: #222222; border: 1px solid #2a2a2a;
    border-radius: 4px; padding: 2px 6px; min-height: 20px;
}
/* Qt 6 squeezes a styled spin box's text to 1 px when its arrows are hidden, unless they are sized */
#QNodesToolbar QDoubleSpinBox::up-button, #QNodesToolbar QDoubleSpinBox::down-button {
    subcontrol-origin: border; width: 0px; border: none;
}
#QNodesToolbar QComboBox:hover, #QNodesToolbar QDoubleSpinBox:hover { border-color: #555555; }
#QNodesToolbar QComboBox:disabled, #QNodesToolbar QDoubleSpinBox:disabled { color: #6e6e6e; }
#QNodesToolbar QComboBox QAbstractItemView {
    color: #e0e0e0; background: #2a2a2a; selection-background-color: #4772b3; border: 1px solid #1a1a1a;
}

#QNodesStatusBar { background: #1f1f1f; border-top: 1px solid #141414; }
#QNodesStatusBar QLabel { color: #a8a8a8; }
#QNodesStatusBar QToolButton {
    color: #b8b8b8; border: none; border-radius: 3px; padding: 1px 8px;
}
#QNodesStatusBar QToolButton:hover { background: #333333; }
#QNodesStatusBar QToolButton:checked { background: #383838; color: #eeeeee; }
#QNodesStatusBar QProgressBar {
    background: #2a2a2a; border: 1px solid #141414; border-radius: 4px;
    color: #f0f0f0; font-size: 8pt; text-align: center;
}
#QNodesStatusBar QProgressBar::chunk { background: #4772b3; border-radius: 3px; }

#QNodesLog {
    background: #181818; color: #c8c8c8; border: none; border-top: 1px solid #141414;
    font-family: Consolas, "DejaVu Sans Mono", Menlo, monospace; font-size: 9pt;
}
"""
