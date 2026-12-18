"""Frames and comments in the node editor.

A frame is a coloured box with a title behind nodes: moving it moves what is inside. A comment is a
note on the canvas. Both are editor only (never run). Items only draw and forward input; the
GraphScene changes the model, so undo, saving and copy/paste work as for nodes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.PyQt.QtCore import QPointF, QRectF, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QFontMetricsF, QPainter, QPainterPath, QPen
from qgis.PyQt.QtWidgets import QGraphicsItem, QGraphicsProxyWidget, QGraphicsTextItem

from ..core.graph import COMMENT, FRAME, Frame
from . import theme
from .items import InlineEdit

if TYPE_CHECKING:
    from .scene import GraphScene

# Colour names stored in the graph -> colour (dark theme friendly).
COLORS = {
    "grey": "#6b6b6b",
    "red": "#b84a4a",
    "orange": "#c07a35",
    "yellow": "#b9a43a",
    "green": "#4f9a55",
    "teal": "#3a9a94",
    "blue": "#4a74b8",
    "purple": "#8457b0",
    "pink": "#b8558f",
}
DEFAULT_COLOR = {FRAME: "grey", COMMENT: "yellow"}
Z_FRAME, Z_COMMENT = -30.0, -5.0  # frames below links (-10), comments below nodes (0)
TITLE_HEIGHT = 30.0
EDGE = 6.0  # a frame takes the mouse on its title and edge only: inside, select as usual
GRIP = 14.0  # bottom-right corner: resize
FRAME_MIN = (140.0, 80.0)
COMMENT_MIN_WIDTH = 120.0
COMMENT_PAD = 9.0
FIT_PAD = 24.0  # space around the nodes when a frame is fitted to them


def color_of(frame: Frame) -> QColor:
    return QColor(COLORS.get(frame.color) or COLORS[DEFAULT_COLOR[frame.kind]])


def fit_rect(nodes: QRectF) -> QRectF:
    """A frame's rectangle around `nodes` (their scene rectangle)."""
    return nodes.adjusted(-FIT_PAD, -FIT_PAD - TITLE_HEIGHT, FIT_PAD, FIT_PAD)


class BoxItem(QGraphicsItem):
    """What frames and comments share: the model, moving, resizing from the corner."""

    def __init__(self, frame: Frame) -> None:
        super().__init__()
        self.frame = frame
        self.w, self.h = float(frame.rect[2]), float(frame.rect[3])
        self._resize: tuple[QPointF, float, float] | None = None
        self._editor: QGraphicsProxyWidget | None = None
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setAcceptHoverEvents(True)
        self.setPos(QPointF(frame.rect[0], frame.rect[1]))

    def gscene(self) -> GraphScene:
        return self.scene()  # type: ignore[return-value]

    @property
    def min_size(self) -> tuple[float, float]:
        return FRAME_MIN

    def model_rect(self) -> tuple[float, float, float, float]:
        return (round(self.x(), 1), round(self.y(), 1), round(self.w, 1), round(self.h, 1))

    def area(self) -> QRectF:
        """The box in scene coordinates."""
        return QRectF(self.pos(), QRectF(0, 0, self.w, self.h).size())

    def set_size(self, w: float, h: float) -> None:
        mw, mh = self.min_size
        w, h = max(mw, w), max(mh, h)
        if (w, h) != (self.w, self.h):
            self.prepareGeometryChange()
            self.w, self.h = w, h
            self.update()

    def sync(self) -> None:
        """Show the model again (after an edit)."""
        self.setPos(QPointF(self.frame.rect[0], self.frame.rect[1]))
        self.set_size(self.frame.rect[2], self.frame.rect[3])
        self.update()

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-2, -2, self.w + 4, self.h + 4)

    def grip_rect(self) -> QRectF:
        return QRectF(self.w - GRIP, self.h - GRIP, GRIP, GRIP)

    def _paint_grip(self, painter: QPainter, color: QColor) -> None:
        painter.setPen(QPen(color, 1.2))
        for d in (4.0, 8.0):
            painter.drawLine(QPointF(self.w - d, self.h - 3), QPointF(self.w - 3, self.h - d))

    def itemChange(self, change, value):  # noqa: N802
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and self.scene() is not None:
            self.gscene().box_moved(self)
        return super().itemChange(change, value)

    def hoverMoveEvent(self, event) -> None:  # noqa: N802
        if self.grip_rect().contains(event.pos()):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        else:
            self.unsetCursor()
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event) -> None:  # noqa: N802
        self.unsetCursor()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.grip_rect().contains(event.pos()):
            self._resize = (event.scenePos(), self.w, self.h)
            if not self.isSelected():
                self.scene().clearSelection()
                self.setSelected(True)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._resize is not None:
            start, w, h = self._resize
            d = event.scenePos() - start
            self.set_size(w + d.x(), h + d.y())
            self.gscene().box_resized(self)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._resize = None
        super().mouseReleaseEvent(event)

    # ---- inline title editor (frames) ---------------------------------------------------

    def _show_editor(self, rect: QRectF, text: str, done) -> None:
        self._close_editor()
        edit = InlineEdit(done)
        edit.setFont(theme.ui_font(10.5, bold=True))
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

            def drop() -> None:  # deferred: we may be inside the editor's own signal handler
                if proxy.scene() is not None:
                    proxy.scene().removeItem(proxy)
                proxy.deleteLater()

            QTimer.singleShot(0, drop)
        self.update()


class FrameItem(BoxItem):
    def __init__(self, frame: Frame) -> None:
        super().__init__(frame)
        self._font = theme.ui_font(10.5, bold=True)
        self.setZValue(self._z())

    def _z(self) -> float:
        return Z_FRAME - min(self.w * self.h / 1e7, 9.0)  # a frame inside a larger one stays on top

    def set_size(self, w: float, h: float) -> None:
        super().set_size(w, h)
        self.setZValue(self._z())

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)
        path.addRect(QRectF(0, 0, self.w, TITLE_HEIGHT))
        path.addRect(QRectF(0, 0, EDGE, self.h))
        path.addRect(QRectF(self.w - EDGE, 0, EDGE, self.h))
        path.addRect(QRectF(0, self.h - EDGE, self.w, EDGE))
        path.addRect(self.grip_rect())
        return path

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = color_of(self.frame)
        body = QRectF(0, 0, self.w, self.h)
        clip = QPainterPath()
        clip.addRoundedRect(body, 6, 6)
        fill = QColor(color)
        fill.setAlpha(40)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawPath(clip)
        painter.save()
        painter.setClipPath(clip)
        title = QColor(color)
        title.setAlpha(150)
        painter.fillRect(QRectF(0, 0, self.w, TITLE_HEIGHT), title)
        painter.restore()
        border = QColor(color)
        border.setAlpha(170)
        painter.setPen(QPen(theme.NODE_SELECTED, 1.6) if self.isSelected() else QPen(border, 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(body, 6, 6)
        if self._editor is None:
            painter.setFont(self._font)
            painter.setPen(theme.NODE_TEXT if self.frame.title else theme.NODE_TEXT_DIM)
            rect = QRectF(10, 0, self.w - 20, TITLE_HEIGHT)
            text = self.frame.title or "Frame (double-click to name)"
            fm = QFontMetricsF(self._font)
            painter.drawText(
                rect,
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width()),
            )
        self._paint_grip(painter, border)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.pos().y() < TITLE_HEIGHT:
            self.open_title_editor()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def open_title_editor(self) -> None:
        def done(result: str | None) -> None:
            self._close_editor()
            if result is not None and self.scene() is not None:
                self.gscene().set_frame(self.frame.id, "Rename frame", title=result.strip())

        self._show_editor(QRectF(6, 3, max(60.0, self.w - 12), TITLE_HEIGHT - 6), self.frame.title, done)


class _NoteText(QGraphicsTextItem):
    """The comment's text; editable after a double-click. Esc cancels, focus out keeps."""

    def __init__(self, owner: CommentItem) -> None:
        super().__init__(owner)
        self.owner = owner

    def focusOutEvent(self, event) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.owner.finish_edit(True)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.owner.finish_edit(False)
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self.owner.finish_edit(True)
            return
        super().keyPressEvent(event)


class CommentItem(BoxItem):
    PLACEHOLDER = "Comment (double-click to write)"

    def __init__(self, frame: Frame) -> None:
        super().__init__(frame)
        self.editing = False
        self.text_item = _NoteText(self)
        self.text_item.setFont(theme.ui_font(9.5))
        self.text_item.setDefaultTextColor(QColor("#ece6cf"))
        self.text_item.setPos(COMMENT_PAD, COMMENT_PAD - 2)
        self.text_item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.text_item.document().contentsChanged.connect(self._fit_height)
        self.text_item.setPlainText(frame.text)
        self.setZValue(Z_COMMENT)
        self._fit_height()

    @property
    def min_size(self) -> tuple[float, float]:
        return (COMMENT_MIN_WIDTH, self._text_height())

    def _text_height(self) -> float:
        if not hasattr(self, "text_item"):
            return 40.0
        return max(40.0, self.text_item.boundingRect().height() + 2 * COMMENT_PAD - 4)

    def set_size(self, w: float, h: float) -> None:
        if hasattr(self, "text_item"):
            self.text_item.setTextWidth(max(COMMENT_MIN_WIDTH, w) - 2 * COMMENT_PAD)
        super().set_size(w, self._text_height())  # height follows the text

    def _fit_height(self) -> None:
        self.set_size(self.w, self.h)

    def sync(self) -> None:
        if not self.editing and self.text_item.toPlainText() != self.frame.text:
            self.text_item.setPlainText(self.frame.text)
        super().sync()

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = color_of(self.frame)
        body = QRectF(0, 0, self.w, self.h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 60))
        painter.drawRoundedRect(body.translated(2, 3), 5, 5)
        painter.setBrush(color.darker(260))
        border = QColor(color)
        border.setAlpha(210)
        painter.setPen(QPen(theme.NODE_SELECTED, 1.6) if self.isSelected() else QPen(border, 1.2))
        painter.drawRoundedRect(body, 5, 5)
        painter.fillRect(QRectF(0, 3, 3, self.h - 6), border)  # a strip on the left, like a note
        if not self.frame.text and not self.editing:
            painter.setFont(self.text_item.font())
            painter.setPen(theme.NODE_TEXT_DIM)
            painter.drawText(
                body.adjusted(COMMENT_PAD + 2, 0, -COMMENT_PAD, 0),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                self.PLACEHOLDER,
            )
        self._paint_grip(painter, border)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.start_edit()
        event.accept()

    def start_edit(self) -> None:
        if self.editing:
            return
        self.editing = True
        self.text_item.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction)
        self.text_item.setAcceptedMouseButtons(Qt.MouseButton.AllButtons)
        self.text_item.setFocus()
        cursor = self.text_item.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.text_item.setTextCursor(cursor)
        self.update()

    def finish_edit(self, accept: bool) -> None:
        if not self.editing:
            return
        self.editing = False
        self.text_item.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.text_item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        cursor = self.text_item.textCursor()
        cursor.clearSelection()
        self.text_item.setTextCursor(cursor)
        text = self.text_item.toPlainText().rstrip()
        if self.text_item.hasFocus():
            self.text_item.clearFocus()
        if accept and text != self.frame.text and self.scene() is not None:
            self.gscene().set_frame(self.frame.id, "Edit comment", text=text)
        else:
            self.text_item.setPlainText(self.frame.text)
        self.update()


def make_item(frame: Frame) -> BoxItem:
    return CommentItem(frame) if frame.kind == COMMENT else FrameItem(frame)
