"""Graphics items of the node editor: sockets, links and nodes.

Items only draw and forward user input. Every change to the graph goes
through the GraphScene, which keeps the model, the items and undo in step.
"""

from __future__ import annotations

import dataclasses
import html
from typing import TYPE_CHECKING, Any

from qgis.PyQt.QtCore import QLineF, QPointF, QRectF, Qt, QTimer
from qgis.PyQt.QtGui import QBrush, QColor, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF
from qgis.PyQt.QtWidgets import QGraphicsItem, QGraphicsPathItem, QGraphicsProxyWidget, QLineEdit

from ..core import pdalpipe
from ..core.registry import NodeType
from ..core.sockets import SocketDef, SocketType
from ..core.values import coerce, drag_step, format_value
from . import theme

if TYPE_CHECKING:
    from ..core.graph import Node
    from .scene import GraphScene

T = SocketType
DATA_TYPES = {T.VECTOR, T.RASTER, T.POINTCLOUD, T.MESH, T.ANY}
TEXT_TYPES = {T.STRING, T.FIELD, T.CRS, T.EXTENT, T.FILE}
MENU_WIDGETS = {"layer", "field", "field_name", "band", "extent", "point"}
Z_LINK, Z_NODE, Z_NODE_SELECTED, Z_DRAG = -10, 0, 1, 50


# =============================================================================
# Sockets
# =============================================================================


class SocketItem(QGraphicsItem):
    def __init__(self, node_item: NodeItem, sdef: SocketDef, is_output: bool) -> None:
        super().__init__(node_item)
        self.node_item = node_item
        self.sdef = sdef
        self.is_output = is_output
        self.hovered = False
        self.dimmed = False  # incompatible with the link being dragged
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setZValue(2)

    @property
    def node_id(self) -> str:
        return self.node_item.node.id

    @property
    def name(self) -> str:
        return self.sdef.name

    def boundingRect(self) -> QRectF:  # noqa: N802
        r = theme.SOCKET_RADIUS + 5
        return QRectF(-r, -r, 2 * r, 2 * r)

    def shape(self) -> QPainterPath:
        p = QPainterPath()
        p.addEllipse(self.boundingRect())
        return p

    @property
    def is_multi(self) -> bool:
        return self.sdef.multi and not self.is_output

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(theme.socket_color(self.sdef.type))
        if self.dimmed:
            color.setAlpha(60)
        r = theme.SOCKET_RADIUS + (1.5 if self.hovered else 0)
        painter.setPen(QPen(theme.SOCKET_BORDER, 1.2))
        painter.setBrush(QBrush(color))
        if self.sdef.meta.get("new_socket"):
            # Group Input / Output: an empty socket; a link to it adds one to the group.
            painter.setPen(QPen(theme.NODE_TEXT_DIM, 1.3, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(0, 0), r, r)
            return
        if self.is_multi:
            # Multi-input: a tall pill that takes any number of links.
            painter.drawRoundedRect(QRectF(-r * 0.8, -r * 1.6, r * 1.6, r * 3.2), r * 0.8, r * 0.8)
        elif self.sdef.type == T.FIELD:
            painter.drawPolygon(QPolygonF([QPointF(0, -r), QPointF(r, 0), QPointF(0, r), QPointF(-r, 0)]))
        else:
            painter.drawEllipse(QPointF(0, 0), r, r)
            if self.sdef.optional and not self.is_output:
                painter.setBrush(QBrush(theme.SOCKET_BORDER))
                painter.drawEllipse(QPointF(0, 0), r * 0.35, r * 0.35)

    def hoverEnterEvent(self, event) -> None:  # noqa: N802
        self.hovered = True
        tip = f"{self.sdef.display_name} ({self.sdef.type.value})"
        if self.sdef.meta.get("new_socket"):
            tip = "Link a node here to add a " + ("group input" if self.is_output else "group output")
        if self.is_multi:
            tip += "<br>Takes several links"
        accepts = self.sdef.meta.get("accepts")
        if accepts and not self.is_output:
            tip += f"<br>Also accepts: {', '.join(accepts)}"
        self.setToolTip(tip)
        self.update()

    def hoverLeaveEvent(self, event) -> None:  # noqa: N802
        self.hovered = False
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.scene().begin_link_drag(self, event.scenePos())
            event.accept()
        else:
            event.ignore()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self.scene().update_link_drag(event.scenePos())

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self.scene().end_link_drag(event.scenePos(), event.screenPos())


# =============================================================================
# Links
# =============================================================================


def link_path(a: QPointF, b: QPointF) -> QPainterPath:
    dx = max(40.0, abs(b.x() - a.x()) * 0.5)
    path = QPainterPath(a)
    path.cubicTo(QPointF(a.x() + dx, a.y()), QPointF(b.x() - dx, b.y()), b)
    return path


class LinkItem(QGraphicsPathItem):
    """A link between two sockets, or (while dragging) a socket and a point."""

    def __init__(self, source: SocketItem | None, target: SocketItem | None, link=None) -> None:
        super().__init__()
        self.source = source
        self.target = target
        self.link = link  # core.graph.Link, None while dragging
        self.free_end = QPointF()
        self.valid = True
        self.insert_hint = False  # a dragged node would be inserted here
        self.setZValue(Z_LINK if link is not None else Z_DRAG)
        if link is not None:
            self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.update_path()

    def endpoints(self) -> tuple[QPointF, QPointF]:
        a = self.source.scenePos() if self.source else self.free_end
        b = self.target.scenePos() if self.target else self.free_end
        return a, b

    def update_path(self) -> None:
        self.prepareGeometryChange()
        self.setPath(link_path(*self.endpoints()))

    def shape(self) -> QPainterPath:
        from qgis.PyQt.QtGui import QPainterPathStroker

        stroker = QPainterPathStroker()
        stroker.setWidth(10)
        return stroker.createStroke(self.path())

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self.path().boundingRect().adjusted(-6, -6, 6, 6)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        sock = self.source or self.target
        color = QColor(theme.socket_color(sock.sdef.type)) if sock else QColor("#ffffff")
        if not self.valid:
            color = theme.LINK_INVALID
        muted = any(s is not None and s.node_item.node.muted for s in (self.source, self.target))
        if muted:
            color.setAlpha(90)
        width = theme.LINK_WIDTH
        if self.insert_hint:
            painter.setPen(QPen(QColor(255, 255, 255, 200), theme.LINK_WIDTH_SELECTED + 4))
            painter.drawPath(self.path())
            width = theme.LINK_WIDTH_SELECTED
        elif self.isSelected():
            # Outline first, then the coloured core: readable on any background.
            painter.setPen(QPen(theme.LINK_SELECTED, theme.LINK_WIDTH_SELECTED + 2))
            painter.drawPath(self.path())
            width = theme.LINK_WIDTH_SELECTED
        else:
            painter.setPen(QPen(QColor(0, 0, 0, 110), width + 2.0))
            painter.drawPath(self.path())
        pen = QPen(color, width)
        if self.link is None:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawPath(self.path())

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        """Double-click a link: a reroute point there."""
        if self.link is not None and self.scene() is not None:
            self.scene().add_reroute(self.link, event.scenePos())
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


# =============================================================================
# Nodes
# =============================================================================


class Row:
    """One line inside a node: an output, an input, or the "Advanced" toggle."""

    __slots__ = ("kind", "sdef", "y", "socket")

    def __init__(self, kind: str, sdef: SocketDef | None, y: float) -> None:
        self.kind = kind  # "output" | "input" | "advanced" | "group" (what a group node holds)
        self.sdef = sdef
        self.y = y
        self.socket: SocketItem | None = None


class InlineEdit(QLineEdit):
    """Line edit used for typing a value into a field; Esc cancels."""

    def __init__(self, on_done) -> None:
        super().__init__()
        self._on_done = on_done
        self._done = False
        self.editingFinished.connect(lambda: self.finish(True))
        self.setStyleSheet(
            "QLineEdit { background: #1d1d1d; color: #f0f0f0; border: 1px solid #4772b3;"
            " border-radius: 4px; padding: 0 4px; selection-background-color: #4772b3; }"
        )

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.finish(False)
            return
        super().keyPressEvent(event)

    def finish(self, accept: bool) -> None:
        if self._done:
            return
        self._done = True
        self._on_done(self.text() if accept else None)


class NodeItem(QGraphicsItem):
    def __init__(self, node: Node, node_type: NodeType | None) -> None:
        super().__init__()
        self.node = node
        self.node_type = node_type
        self.width = theme.NODE_WIDTH
        self.height = theme.HEADER_HEIGHT
        self.rows: list[Row] = []
        self.sockets: dict[tuple[bool, str], SocketItem] = {}
        self.linked_inputs: set[str] = set()
        self.hover_row: Row | None = None
        self.status: str | None = None
        self.error: str | None = None
        self.seconds: float | None = None
        self.preview_label = ""
        self.progress: float | None = None  # 0-100 while running, when the node reports it
        self.formula: str | None = None  # field nodes: the expression they make (scene.update_formulas)
        self.field_use = None  # field nodes: fields.FieldUse, where it is used (scene.update_field_layers)
        self._drag: dict[str, Any] | None = None  # number-field drag state
        self._editor: QGraphicsProxyWidget | None = None
        self._font = theme.ui_font(8.5)
        self._font_bold = theme.ui_font(8.8, bold=True)
        self._font_small = theme.ui_font(7.5)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)
        self.setPos(QPointF(*node.position))
        self.setZValue(Z_NODE)

    # ---- properties ---------------------------------------------------------

    @property
    def collapsed(self) -> bool:
        return bool(self.node.ui.get("collapsed"))

    @property
    def show_advanced(self) -> bool:
        return bool(self.node.ui.get("show_advanced"))

    @property
    def title(self) -> str:
        if self.node.label:
            return self.node.label
        if self.node_type is None:
            return f"Missing: {self.node.type_id}"
        return self.node_type.label

    def gscene(self) -> GraphScene:
        return self.scene()  # type: ignore[return-value]

    # ---- layout ---------------------------------------------------------------

    def _measure_width(self) -> float:
        fm = QFontMetricsF(self._font)
        fmb = QFontMetricsF(self._font_bold)
        w = fmb.horizontalAdvance(self.title) + 56
        if self.node_type is not None:
            for s in self.node_type.inputs + self.node_type.outputs:
                extra = 76 if s.type not in DATA_TYPES else 30
                w = max(w, fm.horizontalAdvance(s.display_name) + extra)
        return max(theme.NODE_WIDTH, min(w, theme.NODE_WIDTH_MAX))

    def _formula_icon(self) -> str:
        """ƒ for a field node's expression, ⛓ for a PDAL pipeline node's stages."""
        return "⛓" if self.node.type_id in pdalpipe.PIPELINE_IDS else "ƒ"

    def relayout(self) -> None:
        """Recompute rows and socket positions (after any structural change)."""
        self.prepareGeometryChange()
        # Sockets are reused, never recreated: one of them may be in the middle
        # of a mouse drag when a relayout happens.
        old_sockets, self.sockets = self.sockets, {}
        self.rows = []
        self.width = self._measure_width()
        if self.node_type is None:
            self.height = theme.HEADER_HEIGHT + theme.ROW_HEIGHT + theme.BOTTOM_PAD
            self._drop_sockets(old_sockets)
            return

        y = theme.HEADER_HEIGHT + 4
        for sdef in self.node_type.outputs:
            self.rows.append(Row("output", sdef, y))
            y += theme.ROW_HEIGHT
        hidden_adv = 0
        adv_rows: list[Row] = []
        for sdef in self.node_type.inputs:
            is_adv = bool(sdef.meta.get("advanced")) and sdef.name not in self.linked_inputs
            row = Row("input", sdef, 0)
            if is_adv:
                adv_rows.append(row)
                hidden_adv += 1
            else:
                row.y = y
                self.rows.append(row)
                y += theme.ROW_HEIGHT
        if adv_rows:
            self.rows.append(Row("advanced", None, y))
            y += theme.ROW_HEIGHT
            if self.show_advanced:
                for row in adv_rows:
                    row.y = y
                    self.rows.append(row)
                    y += theme.ROW_HEIGHT
            else:
                for row in adv_rows:  # sockets still exist, parked on the toggle row
                    row.y = -1
                    self.rows.append(row)
        if self.node.type_id.startswith("group:"):
            # Always a body to double-click, also for a group without sockets.
            self.rows.append(Row("group", None, y))
            y += theme.ROW_HEIGHT
        if self.formula is not None:
            self.rows.append(Row("formula", None, y))
            y += theme.ROW_HEIGHT
        if self.field_use is not None:
            self.rows.append(Row("uses", None, y))
            y += theme.ROW_HEIGHT - 6
        self.height = y + theme.BOTTOM_PAD

        mid_header = theme.HEADER_HEIGHT / 2
        for row in self.rows:
            if row.sdef is None or row.sdef.meta.get("no_socket"):
                continue
            is_out = row.kind == "output"
            sock = old_sockets.pop((is_out, row.sdef.name), None) or SocketItem(self, row.sdef, is_out)
            row.socket = sock
            self.sockets[(is_out, row.sdef.name)] = sock
            if self.collapsed:
                sock.setPos(self.width if is_out else 0, mid_header)
                sock.setVisible(is_out or row.sdef.name in self.linked_inputs)
            elif row.y < 0:
                sock.setVisible(False)
                sock.setPos(0, self._advanced_row().y + theme.ROW_HEIGHT / 2)
            else:
                sock.setPos(self.width if is_out else 0, row.y + theme.ROW_HEIGHT / 2)
        if self.collapsed:
            self.height = theme.HEADER_HEIGHT
        self._drop_sockets(old_sockets)
        self.update()

    def _drop_sockets(self, sockets: dict) -> None:
        for sock in sockets.values():
            if sock.scene() is not None:
                sock.scene().removeItem(sock)

    def _advanced_row(self) -> Row:
        return next(r for r in self.rows if r.kind == "advanced")

    def socket(self, is_output: bool, name: str) -> SocketItem | None:
        return self.sockets.get((is_output, name))

    def visible_rows(self) -> list[Row]:
        if self.collapsed:
            return []
        return [r for r in self.rows if r.y >= 0]

    # ---- geometry ---------------------------------------------------------------

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-4, -20, self.width + 8, self.height + 40)

    def body_rect(self) -> QRectF:
        return QRectF(0, 0, self.width, self.height)

    def field_rect(self, row: Row) -> QRectF:
        h = theme.FIELD_HEIGHT
        return QRectF(theme.ROW_PAD, row.y + (theme.ROW_HEIGHT - h) / 2, self.width - 2 * theme.ROW_PAD, h)

    def has_field(self, row: Row) -> bool:
        return (
            row.kind == "input"
            and row.sdef is not None
            and row.sdef.name not in self.linked_inputs
            and (row.sdef.type not in DATA_TYPES or bool(row.sdef.meta.get("widget")))
            and not self.node.muted
            and self.node.type_id != "qnodes.group_output"  # it only collects what the group gives
        )

    def row_at(self, pos: QPointF) -> Row | None:
        for row in self.visible_rows():
            if row.y <= pos.y() < row.y + theme.ROW_HEIGHT:
                return row
        return None

    def badge_rect(self) -> QRectF:
        return QRectF(self.width - 22, (theme.HEADER_HEIGHT - 14) / 2, 14, 14)

    def chevron_rect(self) -> QRectF:
        return QRectF(4, 0, 18, theme.HEADER_HEIGHT)

    def itemChange(self, change, value):  # noqa: N802
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene() is not None:
            self.gscene().node_moved(self)
        elif change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            self.setZValue(Z_NODE_SELECTED if value else Z_NODE)
        return super().itemChange(change, value)

    # ---- painting -----------------------------------------------------------------

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        body = self.body_rect()
        r = theme.NODE_RADIUS
        muted = self.node.muted
        category = self.node_type.category if self.node_type else ""
        header = (
            theme.HEADER_MISSING
            if self.node_type is None
            else theme.header_color(category, self.node.type_id)
        )
        if muted:
            header = QColor(header)
            header.setHsv(header.hue(), int(header.saturation() * 0.3), int(header.value() * 0.7))

        # Shadow
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 70))
        painter.drawRoundedRect(body.translated(2, 3), r, r)

        # Body + header (header is clipped to the rounded body shape).
        clip = QPainterPath()
        clip.addRoundedRect(body, r, r)
        painter.setBrush(theme.NODE_BODY_MUTED if muted else theme.NODE_BODY)
        painter.drawPath(clip)
        painter.save()
        painter.setClipPath(clip)
        painter.fillRect(QRectF(0, 0, self.width, theme.HEADER_HEIGHT), header)
        painter.restore()

        # Outline
        if self.isSelected():
            painter.setPen(QPen(theme.NODE_SELECTED, 1.6))
        else:
            painter.setPen(QPen(theme.NODE_BORDER, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(body, r, r)

        self._paint_header(painter, muted)
        for row in self.visible_rows():
            self._paint_row(painter, row)
        self._paint_footer(painter)

    def _paint_header(self, painter: QPainter, muted: bool) -> None:
        # Collapse chevron
        c = self.chevron_rect().center()
        painter.setPen(QPen(theme.NODE_TEXT, 1.4))
        if self.collapsed:
            pts = [QPointF(c.x() - 2, c.y() - 4), QPointF(c.x() + 2.5, c.y()), QPointF(c.x() - 2, c.y() + 4)]
        else:
            pts = [QPointF(c.x() - 4, c.y() - 2), QPointF(c.x(), c.y() + 2.5), QPointF(c.x() + 4, c.y() - 2)]
        painter.drawPolyline(QPolygonF(pts))

        # Title
        painter.setFont(self._font_bold)
        painter.setPen(theme.NODE_TEXT_DIM if muted else theme.NODE_TEXT)
        fm = QFontMetricsF(self._font_bold)
        title_rect = QRectF(24, 0, self.width - 24 - 28, theme.HEADER_HEIGHT)
        text = self.title + ("  (muted)" if muted else "")
        painter.drawText(
            title_rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            fm.elidedText(text, Qt.TextElideMode.ElideRight, title_rect.width()),
        )

        # Progress strip along the bottom of the header while the node runs
        if self.status == "running":
            strip = QRectF(4, theme.HEADER_HEIGHT - 4, self.width - 8, 3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 90))
            painter.drawRoundedRect(strip, 1.5, 1.5)
            if self.progress:
                done = QRectF(
                    strip.left(), strip.top(), strip.width() * self.progress / 100.0, strip.height()
                )
                painter.setBrush(theme.STATUS_COLORS["running"].lighter(120))
                painter.drawRoundedRect(done, 1.5, 1.5)

        # Status badge
        if self.status:
            color = theme.STATUS_COLORS.get(self.status, theme.STATUS_COLORS["skipped"])
            b = self.badge_rect()
            painter.setPen(QPen(QColor(0, 0, 0, 120), 1))
            painter.setBrush(color)
            if self.status == "blocked":
                # A play button: click to run this node.
                painter.drawRoundedRect(b, 3, 3)
                painter.setBrush(QColor("#1d1d1d"))
                painter.setPen(Qt.PenStyle.NoPen)
                cx, cy = b.center().x(), b.center().y()
                painter.drawPolygon(
                    QPolygonF([QPointF(cx - 3, cy - 4), QPointF(cx + 4, cy), QPointF(cx - 3, cy + 4)])
                )
            elif self.status in ("error", "unavailable"):
                painter.drawEllipse(b.center(), 6.5, 6.5)
                painter.setPen(QPen(QColor("#ffffff"), 1.8))
                cx, cy = b.center().x(), b.center().y()
                painter.drawLine(QLineF(cx, cy - 3.5, cx, cy + 0.8))
                painter.drawPoint(QPointF(cx, cy + 3.3))
            else:
                painter.drawEllipse(b.center(), 4.5, 4.5)

    def _paint_row(self, painter: QPainter, row: Row) -> None:
        painter.setFont(self._font)
        fm = QFontMetricsF(self._font)
        pad = theme.ROW_PAD
        mid = int(Qt.AlignmentFlag.AlignVCenter)

        if row.kind == "group":
            scene = self.gscene()
            n = scene.group_size(self.node.id) if scene is not None else 0
            painter.setPen(theme.NODE_TEXT_DIM)
            painter.drawText(
                QRectF(pad, row.y, self.width - 2 * pad, theme.ROW_HEIGHT),
                mid | int(Qt.AlignmentFlag.AlignLeft),
                f"▸  {n} node{'s' if n != 1 else ''} inside · double-click",
            )
            return

        if row.kind == "formula":
            rect = QRectF(pad, row.y + 3, self.width - 2 * pad, theme.ROW_HEIGHT - 6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.FIELD_BG_DARK)
            painter.drawRoundedRect(rect, theme.FIELD_RADIUS, theme.FIELD_RADIUS)
            painter.setFont(self._font_small)
            painter.setPen(theme.NODE_TEXT_DIM)
            fm_small = QFontMetricsF(self._font_small)
            inner = rect.adjusted(6, 0, -6, 0)
            icon = self._formula_icon() + "  "
            # a pipeline keeps its newest steps in view, an expression its start
            elide = Qt.TextElideMode.ElideRight if icon.startswith("ƒ") else Qt.TextElideMode.ElideLeft
            text = fm_small.elidedText(
                self.formula or "", elide, inner.width() - fm_small.horizontalAdvance(icon)
            )
            painter.drawText(inner, mid | int(Qt.AlignmentFlag.AlignLeft), icon + text)
            return

        if row.kind == "uses":
            use = self.field_use
            painter.setFont(self._font_small)
            painter.setPen(theme.FIELD_WARN if use.missing else theme.NODE_TEXT_DIM)
            inner = QRectF(pad + 6, row.y - 3, self.width - 2 * pad - 12, theme.ROW_HEIGHT - 6)
            painter.drawText(
                inner,
                mid | int(Qt.AlignmentFlag.AlignLeft),
                QFontMetricsF(self._font_small).elidedText(
                    use.text(), Qt.TextElideMode.ElideRight, inner.width()
                ),
            )
            return

        if row.kind == "advanced":
            n = sum(1 for r in self.rows if r.kind == "input" and r.sdef and r.sdef.meta.get("advanced"))
            arrow = "▾" if self.show_advanced else "▸"
            painter.setPen(theme.NODE_TEXT_DIM)
            painter.drawText(
                QRectF(pad, row.y, self.width - 2 * pad, theme.ROW_HEIGHT),
                mid | int(Qt.AlignmentFlag.AlignLeft),
                f"{arrow}  Advanced ({n})",
            )
            return

        sdef = row.sdef
        if sdef is None:
            return
        label = sdef.display_name
        text_rect = QRectF(pad + 4, row.y, self.width - 2 * pad - 8, theme.ROW_HEIGHT)

        if row.kind == "output":
            painter.setPen(theme.NODE_TEXT)
            painter.drawText(
                text_rect,
                mid | int(Qt.AlignmentFlag.AlignRight),
                fm.elidedText(label, Qt.TextElideMode.ElideRight, text_rect.width()),
            )
            return

        if not self.has_field(row):
            painter.setPen(theme.NODE_TEXT if sdef.name in self.linked_inputs else theme.NODE_TEXT_DIM)
            painter.drawText(
                text_rect,
                mid | int(Qt.AlignmentFlag.AlignLeft),
                fm.elidedText(label, Qt.TextElideMode.ElideRight, text_rect.width()),
            )
            return

        value = self.node.values.get(sdef.name, sdef.default)
        f = self.field_rect(row)
        hovered = row is self.hover_row
        inner = f.adjusted(7, 0, -7, 0)

        if sdef.type == T.BOOL:
            box = QRectF(f.left() + 2, f.center().y() - 7, 14, 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.ACCENT if value else (theme.FIELD_BG_HOVER if hovered else theme.FIELD_BG))
            painter.drawRoundedRect(box, 3, 3)
            if value:
                painter.setPen(QPen(QColor("#ffffff"), 1.8))
                painter.drawPolyline(
                    QPolygonF(
                        [
                            QPointF(box.left() + 3.5, box.center().y()),
                            QPointF(box.left() + 6, box.bottom() - 4),
                            QPointF(box.right() - 3.5, box.top() + 4),
                        ]
                    )
                )
            painter.setPen(theme.NODE_TEXT)
            lr = QRectF(box.right() + 7, row.y, f.right() - box.right() - 7, theme.ROW_HEIGHT)
            painter.drawText(
                lr,
                mid | int(Qt.AlignmentFlag.AlignLeft),
                fm.elidedText(label, Qt.TextElideMode.ElideRight, lr.width()),
            )
            return

        is_number = (
            sdef.type in (T.NUMBER, T.INTEGER)
            and not sdef.meta.get("choices")
            and not sdef.meta.get("widget")
        )
        is_menu = bool(sdef.meta.get("choices")) or sdef.meta.get("widget") in MENU_WIDGETS
        bg = theme.FIELD_BG if is_number else theme.FIELD_BG_DARK
        if hovered:
            bg = theme.FIELD_BG_HOVER if is_number else QColor("#2c2c2c")
        if self._drag is not None and self._drag.get("row") is row and self._drag.get("moved"):
            bg = theme.ACCENT
        painter.setPen(QPen(QColor("#1a1a1a"), 1) if not is_number else Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(f, theme.FIELD_RADIUS, theme.FIELD_RADIUS)

        if sdef.meta.get("widget") == "layer":
            shown = self.gscene().layer_display_name(value) if value else ""
        else:
            shown = format_value(sdef, value)
        if is_menu:
            inner = inner.adjusted(0, 0, -12, 0)
            c = QPointF(f.right() - 10, f.center().y())
            painter.setPen(QPen(theme.NODE_TEXT_DIM, 1.3))
            painter.drawPolyline(
                QPolygonF(
                    [QPointF(c.x() - 3, c.y() - 1.5), c + QPointF(0, 1.5), QPointF(c.x() + 3, c.y() - 1.5)]
                )
            )
        if sdef.meta.get("widget") in ("save_file", "open_file", "folder") or sdef.type == T.FILE:
            inner = inner.adjusted(0, 0, -14, 0)
            painter.setPen(theme.NODE_TEXT_DIM)
            painter.drawText(
                QRectF(f.right() - 20, f.top(), 16, f.height()), int(Qt.AlignmentFlag.AlignCenter), "…"
            )

        if not shown:
            painter.setPen(theme.NODE_TEXT_DIM)
            placeholder = "Choose layer…" if sdef.meta.get("widget") == "layer" else label
            painter.drawText(
                inner,
                mid | int(Qt.AlignmentFlag.AlignLeft),
                fm.elidedText(placeholder, Qt.TextElideMode.ElideRight, inner.width()),
            )
            return
        value_w = min(fm.horizontalAdvance(shown), inner.width() * (0.6 if is_number else 0.66))
        label_w = inner.width() - value_w - 6
        painter.setPen(theme.FIELD_TEXT if is_number else theme.NODE_TEXT_DIM)
        if label_w > 18:
            painter.drawText(
                QRectF(inner.left(), f.top(), label_w, f.height()),
                mid | int(Qt.AlignmentFlag.AlignLeft),
                fm.elidedText(label, Qt.TextElideMode.ElideRight, label_w),
            )
        swatch = QColor(shown) if sdef.meta.get("widget") == "color" else None
        if swatch is not None and swatch.isValid():  # a colour: show it, not its #code
            box = QRectF(inner.right() - 30, f.top() + 4, 30, f.height() - 8)
            painter.setPen(QPen(QColor(255, 255, 255, 110), 1))  # visible for dark colours too
            painter.setBrush(QColor("#ffffff"))  # under transparent colours
            painter.drawRoundedRect(box, 3, 3)
            painter.setBrush(swatch)
            painter.drawRoundedRect(box, 3, 3)
            return
        painter.setPen(theme.FIELD_TEXT)
        painter.drawText(
            QRectF(inner.right() - value_w, f.top(), value_w, f.height()),
            mid | int(Qt.AlignmentFlag.AlignRight),
            fm.elidedText(shown, Qt.TextElideMode.ElideLeft, value_w),
        )

    def _paint_footer(self, painter: QPainter) -> None:
        parts = []
        if self.status == "running" and self.progress is not None:
            parts.append(f"{self.progress:.0f} %")
        if self.seconds is not None and self.status in ("ok", "cached"):
            s = self.seconds
            parts.append(f"{s * 1000:.0f} ms" if s < 1 else f"{s:.2f} s")
        if not parts and not self.preview_label:
            return
        painter.setFont(self._font_small)
        fm = QFontMetricsF(self._font_small)
        x = 2.0
        y = self.height + 3
        if self.preview_label:
            w = fm.horizontalAdvance(self.preview_label) + 10
            pill = QRectF(x, y, w, 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(224, 160, 48, 50))
            painter.drawRoundedRect(pill, 7, 7)
            painter.setPen(theme.PREVIEW_TAG)
            painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), self.preview_label)
            x += w + 6
        if parts:
            painter.setPen(theme.NODE_TEXT_DIM)
            painter.drawText(
                QRectF(x, y, self.width, 14),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                "  ·  ".join(parts),
            )

    # ---- status -------------------------------------------------------------------

    def set_status(
        self, status: str | None, error: str | None = None, seconds: float | None = None, preview: str = ""
    ) -> None:
        self.status, self.error, self.seconds, self.preview_label = status, error, seconds, preview
        if status != "running":
            self.progress = None
        self.update()

    def set_progress(self, percent: float | None) -> None:
        self.progress = percent
        self.update()

    # ---- interaction ----------------------------------------------------------------

    def hoverMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.pos()
        row = self.row_at(pos)
        if row is not self.hover_row:
            self.hover_row = row
            self.update()
        tip = ""
        if pos.y() < theme.HEADER_HEIGHT:
            if self.badge_rect().contains(pos) and self.status:
                tip = (
                    self.error
                    if self.status == "blocked" and self.error
                    else {
                        "blocked": "Manual node: click to run it (preview)",
                        "cached": "Up to date (cached)",
                        "ok": "Up to date",
                        "skipped": "Waiting for an input",
                    }.get(self.status, self.error or self.status)
                )
            elif self.node_type is not None:
                tip = f"<b>{self.node_type.label}</b><br>{self.node_type.description or self.node_type.id}"
        elif row is not None and row.kind == "uses" and self.field_use is not None:
            tip = self.field_use.tooltip()
        elif row is not None and row.kind == "formula" and self._formula_icon() != "ƒ":
            tip = (
                "<b>The PDAL pipeline up to this node</b> (runs in one go at the → Point cloud "
                "or → Raster node)<br><code>"
                + html.escape(self.formula or "")
                + "</code><br>… = not linked yet, or only known after a run"
            )
        elif row is not None and row.kind == "formula":
            tip = (
                "<b>The expression this node makes</b> (evaluated per feature where it is used)<br><code>"
                + html.escape(self.formula or "")
                + "</code><br>… = only known after a run"
            )
        elif row is not None and row.sdef is not None:
            tip = f"{row.sdef.display_name} ({row.sdef.type.value})"
            if row.sdef.meta.get("description"):
                tip += "<br>" + html.escape(str(row.sdef.meta["description"]))
            if (
                self.has_field(row)
                and row.sdef.type in (T.NUMBER, T.INTEGER)
                and not row.sdef.meta.get("widget")
            ):
                tip += "<br>Drag to change (Shift: fine) · click to type"
            if row.sdef.meta.get("dynamic"):
                tip += "<br>Alt+click: data-defined (expression per feature)"
            if row.sdef.meta.get("widget") == "processing":
                tip += "<br>Click to edit in the parameter panel"
        self.setToolTip(tip)

    def hoverLeaveEvent(self, event) -> None:  # noqa: N802
        self.hover_row = None
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos = event.pos()
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier and mods & Qt.KeyboardModifier.ShiftModifier:
            self.gscene().connect_to_viewer(self)
            event.accept()
            return
        if pos.y() < theme.HEADER_HEIGHT:
            if self.chevron_rect().contains(pos):
                self.gscene().toggle_collapsed([self])
                event.accept()
                return
            if self.status == "blocked" and self.badge_rect().contains(pos):
                self.gscene().request_run_node(self.node.id)
                event.accept()
                return
            super().mousePressEvent(event)
            return
        row = self.row_at(pos)
        if row is not None and row.kind == "advanced":
            self.gscene().toggle_advanced(self)
            event.accept()
            return
        if row is not None and self.has_field(row) and self.field_rect(row).contains(pos):
            self._press_field(row, event)
            event.accept()
            return
        super().mousePressEvent(event)

    def _press_field(self, row: Row, event) -> None:
        sdef = row.sdef
        if sdef is None:
            return
        scene = self.gscene()
        value = self.node.values.get(sdef.name, sdef.default)
        alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        if sdef.type == T.BOOL and not alt:
            scene.set_value(self.node.id, sdef.name, not value)
        elif sdef.meta.get("widget") != "layer" and scene.edit_field(self, sdef, event.screenPos(), alt):
            pass
        elif sdef.meta.get("widget") == "layer":
            scene.pick_layer(self, sdef, event.screenPos())
        elif sdef.meta.get("choices"):
            scene.pick_choice(self, sdef, event.screenPos())
        elif sdef.type == T.FILE or sdef.meta.get("widget") in ("save_file", "open_file", "folder"):
            f = self.field_rect(row)
            if event.pos().x() > f.right() - 22:
                scene.browse_file(self, sdef)
            else:
                self.open_editor(row)
        elif sdef.type in (T.NUMBER, T.INTEGER):
            self._drag = {"row": row, "x": event.scenePos().x(), "start": value, "moved": False}
            scene.begin_edit()
        else:
            self.open_editor(row)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag is None:
            super().mouseMoveEvent(event)
            return
        dx = event.scenePos().x() - self._drag["x"]
        if not self._drag["moved"] and abs(dx) < 3:
            return
        self._drag["moved"] = True
        sdef = self._drag["row"].sdef
        start = self._drag["start"] if self._drag["start"] is not None else 0
        step = drag_step(sdef, start)
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            step /= 10
        px_per_step = 8.0 if sdef.type == T.INTEGER else 4.0
        try:
            value = coerce(sdef, str(float(start) + round(dx / px_per_step) * step))
        except ValueError:
            return
        self.gscene().set_value(self.node.id, sdef.name, value, record=False)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag is None:
            super().mouseReleaseEvent(event)
            return
        drag, self._drag = self._drag, None
        if drag["moved"]:
            self.gscene().end_edit(f"Change {drag['row'].sdef.display_name}")
        else:
            self.gscene().cancel_edit()
            self.open_editor(drag["row"])
        self.update()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        scene = self.gscene()
        if (
            scene is not None
            and scene.is_group_node(self.node.id)
            and not self.chevron_rect().contains(event.pos())
        ):
            row = self.row_at(event.pos())
            if row is None or not (self.has_field(row) and self.field_rect(row).contains(event.pos())):
                scene.enter_group(self)  # anywhere but a value field, header included
                event.accept()
                return
        if scene is not None and self.node.type_id in ("qnodes.group_input", "qnodes.group_output"):
            row = self.row_at(event.pos())
            if row is not None and row.sdef is not None and not row.sdef.meta.get("new_socket"):
                self.rename_group_socket(row.sdef)  # the group's input / output names
                event.accept()
                return
        if event.pos().y() < theme.HEADER_HEIGHT and not self.chevron_rect().contains(event.pos()):
            self.open_title_editor()
            event.accept()
            return
        row = self.row_at(event.pos())
        if row is None or not self.has_field(row):
            self.gscene().open_parameters(self)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def rename_group_socket(self, sdef) -> None:
        from qgis.PyQt.QtWidgets import QInputDialog

        scene = self.gscene()
        parent = scene.views()[0] if scene.views() else None
        label, ok = QInputDialog.getText(parent, "Rename group socket", "Name:", text=sdef.display_name)
        if ok:
            scene.rename_group_socket(self, sdef, label)

    # ---- inline editing ------------------------------------------------------------

    def open_editor(self, row: Row) -> None:
        sdef = row.sdef
        if sdef is None:
            return
        value = self.node.values.get(sdef.name, sdef.default)
        if isinstance(value, list):
            text = ", ".join(str(v) for v in value)
        else:
            text = (
                "" if value is None else (format_value(sdef, value) if sdef.type == T.NUMBER else str(value))
            )
        if sdef.type == T.NUMBER and value is not None:
            text = repr(float(value)).rstrip("0").rstrip(".") if "e" not in repr(float(value)) else str(value)

        def done(result: str | None) -> None:
            if result is not None:
                try:
                    self.gscene().set_value(self.node.id, sdef.name, coerce(sdef, result))
                except ValueError as exc:
                    self.gscene().show_message(str(exc))
            self._close_editor()

        self._show_editor(self.field_rect(row), text, done)

    def open_editor_for(self, name: str) -> None:
        row = next((r for r in self.visible_rows() if r.sdef is not None and r.sdef.name == name), None)
        if row is not None:
            self.open_editor(row)

    def open_title_editor(self) -> None:
        def done(result: str | None) -> None:
            if result is not None:
                self.gscene().rename_node(self.node.id, result.strip() or None)
            self._close_editor()

        self._show_editor(QRectF(22, 3, self.width - 50, theme.HEADER_HEIGHT - 6), self.title, done)

    def _show_editor(self, rect: QRectF, text: str, done) -> None:
        self._close_editor()
        edit = InlineEdit(done)
        edit.setFont(self._font)
        edit.setText(text)
        proxy = QGraphicsProxyWidget(self)
        proxy.setWidget(edit)
        proxy.setGeometry(rect)
        proxy.setZValue(10)
        self._editor = proxy
        edit.selectAll()
        edit.setFocus()
        proxy.setFocus()

    def _close_editor(self) -> None:
        proxy, self._editor = self._editor, None
        if proxy is not None:
            # Deferred: we may be inside the editor's own signal handler.
            def drop() -> None:
                if proxy.scene() is not None:
                    proxy.scene().removeItem(proxy)
                proxy.deleteLater()

            QTimer.singleShot(0, drop)
        self.update()


# =============================================================================
# Reroute points
# =============================================================================

REROUTE_SIZE = (44.0, 16.0)  # wide enough to grab between its two sockets


class RerouteItem(NodeItem):
    """A reroute point: a small pill on a link, input on the left, output on the right, in the
    colour of what passes through. Drag the middle to move it; drag a socket to link."""

    def __init__(self, node: Node, node_type: NodeType | None) -> None:
        super().__init__(node, node_type)
        self.passes: SocketDef | None = None  # what arrives (scene.update_reroutes), None: nothing yet

    @property
    def title(self) -> str:
        return self.node.label or "Reroute"

    def relayout(self) -> None:
        self.prepareGeometryChange()
        self.width, self.height = REROUTE_SIZE
        self.rows = []
        if self.node_type is None:
            return
        for is_out, base in ((False, self.node_type.inputs[0]), (True, self.node_type.outputs[0])):
            sdef = dataclasses.replace(base, type=self.passes.type) if self.passes is not None else base
            sock = self.sockets.get((is_out, base.name))
            if sock is None:
                sock = SocketItem(self, sdef, is_out)
                self.sockets[(is_out, base.name)] = sock
            sock.sdef = sdef
            sock.setPos(self.width if is_out else 0, self.height / 2)
            sock.update()
        self.update()

    def set_passes(self, sdef: SocketDef | None) -> None:
        if sdef != self.passes:
            self.passes = sdef
            self.relayout()

    def boundingRect(self) -> QRectF:  # noqa: N802
        r = theme.SOCKET_RADIUS + 6
        return QRectF(-r, -r, self.width + 2 * r, self.height + 2 * r)

    def body_rect(self) -> QRectF:
        return QRectF(0, 0, self.width, self.height)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(theme.socket_color(self.passes.type)) if self.passes else QColor(theme.NODE_TEXT_DIM)
        painter.setBrush(theme.NODE_BODY)
        pen = QPen(theme.NODE_SELECTED, 1.6) if self.isSelected() else QPen(color, 1.4)
        painter.setPen(pen)
        h = self.height
        painter.drawRoundedRect(self.body_rect(), h / 2, h / 2)
        painter.setPen(QPen(color, 2.0))
        painter.drawLine(QPointF(4, h / 2), QPointF(self.width - 4, h / 2))

    def hoverMoveEvent(self, event) -> None:  # noqa: N802
        self.setToolTip(
            "Reroute point: drag to move; drag a socket to link; X deletes it and keeps the link"
            + (f"<br>Passes on: {self.passes.type.value}" if self.passes else "")
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        QGraphicsItem.mousePressEvent(self, event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        QGraphicsItem.mouseMoveEvent(self, event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        QGraphicsItem.mouseReleaseEvent(self, event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        event.accept()
