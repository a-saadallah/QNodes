"""Node editor canvas.

Phase 1 work in progress: grid, pan and zoom are here; node items, sockets,
link dragging and the add-node search menu come next (see docs/DESIGN.md).
"""

from __future__ import annotations

import math

from qgis.PyQt.QtCore import QRectF, Qt
from qgis.PyQt.QtGui import QColor, QPainter, QPen
from qgis.PyQt.QtWidgets import QGraphicsScene, QGraphicsView

GRID_SMALL = 20
GRID_LARGE = 100


class NodeScene(QGraphicsScene):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSceneRect(QRectF(-50000, -50000, 100000, 100000))
        self.setBackgroundBrush(QColor(40, 40, 40))
        self._pen_small = QPen(QColor(52, 52, 52), 1)
        self._pen_large = QPen(QColor(30, 30, 30), 2)

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        super().drawBackground(painter, rect)
        for step, pen in ((GRID_SMALL, self._pen_small), (GRID_LARGE, self._pen_large)):
            painter.setPen(pen)
            left = int(math.floor(rect.left() / step) * step)
            top = int(math.floor(rect.top() / step) * step)
            x = left
            while x < rect.right():
                painter.drawLine(int(x), int(rect.top()), int(x), int(rect.bottom()))
                x += step
            y = top
            while y < rect.bottom():
                painter.drawLine(int(rect.left()), int(y), int(rect.right()), int(y))
                y += step


class NodeView(QGraphicsView):
    def __init__(self, scene: NodeScene, parent=None) -> None:
        super().__init__(scene, parent)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self._panning = False
        self._last = None

    def wheelEvent(self, event) -> None:  # noqa: N802
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        zoom = self.transform().m11() * factor
        if 0.1 < zoom < 4:
            self.scale(factor, factor)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning, self._last = (
                True,
                event.position().toPoint() if hasattr(event, "position") else event.pos(),
            )
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._panning:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            delta = pos - self._last
            self._last = pos
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = False
            self.unsetCursor()
            return
        super().mouseReleaseEvent(event)
