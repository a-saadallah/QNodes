"""The drawn preview region: a rectangle on the map that previews are clipped to.

Drawn with a map tool (or taken from the current map view), shown on the canvas as a dashed
outline while "Preview region" is the sampling mode, saved in the project.
"""

from __future__ import annotations

import json

from qgis.core import QgsCoordinateReferenceSystem, QgsGeometry, QgsProject, QgsRectangle
from qgis.PyQt.QtCore import QObject, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor

from ..compat import POLYGON_GEOMETRY

PROJECT_KEY = "preview_region"  # in the "qnodes" project scope


class PreviewRegion(QObject):
    changed = pyqtSignal()

    def __init__(self, iface, parent=None) -> None:
        super().__init__(parent)
        self.iface = iface
        self.rect: tuple[float, float, float, float] | None = None  # xmin, ymin, xmax, ymax
        self.crs: str | None = None  # authid of `rect`
        self.visible = False
        self._band = None
        self._tool = None
        self._previous_tool = None
        canvas = self.canvas()
        if canvas is not None:
            canvas.destinationCrsChanged.connect(self._update_band)

    def canvas(self):
        return self.iface.mapCanvas() if self.iface is not None else None

    @property
    def is_set(self) -> bool:
        return self.rect is not None

    # ---- setting it ------------------------------------------------------------------------

    def set(
        self, rect: QgsRectangle | None, crs: QgsCoordinateReferenceSystem | str | None, notify: bool = True
    ) -> None:
        if rect is None or rect.isEmpty():
            self.rect, self.crs = None, None
        else:
            self.rect = (rect.xMinimum(), rect.yMinimum(), rect.xMaximum(), rect.yMaximum())
            self.crs = crs.authid() if isinstance(crs, QgsCoordinateReferenceSystem) else crs
        self._update_band()
        if notify:
            self.changed.emit()

    def clear(self) -> None:
        self.set(None, None)

    def use_map_view(self) -> bool:
        canvas = self.canvas()
        if canvas is None:
            return False
        self.set(canvas.extent(), canvas.mapSettings().destinationCrs())
        return True

    def draw(self) -> bool:
        """Let the user drag a rectangle on the map; the previous map tool comes back after."""
        from qgis.gui import QgsMapToolExtent

        canvas = self.canvas()
        if canvas is None:
            return False
        self.stop_drawing()
        tool = QgsMapToolExtent(canvas)
        tool.extentChanged.connect(self._drawn)
        self._previous_tool = canvas.mapTool()
        self._tool = tool
        canvas.setMapTool(tool)
        canvas.window().raise_()
        canvas.setFocus()
        return True

    def _drawn(self, rect: QgsRectangle) -> None:
        canvas = self.canvas()
        crs = canvas.mapSettings().destinationCrs() if canvas is not None else None
        self.stop_drawing()
        if not rect.isEmpty():
            self.set(rect, crs)

    def stop_drawing(self) -> None:
        tool, self._tool = self._tool, None
        canvas = self.canvas()
        if tool is None or canvas is None:
            return
        if canvas.mapTool() is tool:
            canvas.unsetMapTool(tool)
            if self._previous_tool is not None and self._previous_tool is not tool:
                canvas.setMapTool(self._previous_tool)
        self._previous_tool = None

    @property
    def drawing(self) -> bool:
        return self._tool is not None

    # ---- on the map --------------------------------------------------------------------------

    def show(self, on: bool) -> None:
        self.visible = on
        self._update_band()

    def _update_band(self, *_) -> None:
        canvas = self.canvas()
        if canvas is None:
            return
        if self._band is None:
            from qgis.gui import QgsRubberBand

            self._band = QgsRubberBand(canvas, POLYGON_GEOMETRY)
            self._band.setColor(QColor(224, 160, 48, 230))
            self._band.setFillColor(QColor(224, 160, 48, 25))
            self._band.setWidth(2)
            self._band.setLineStyle(Qt.PenStyle.DashLine)
        if self.rect is None or not self.visible:
            self._band.reset(POLYGON_GEOMETRY)
            return
        crs = QgsCoordinateReferenceSystem(self.crs) if self.crs else canvas.mapSettings().destinationCrs()
        self._band.setToGeometry(QgsGeometry.fromRect(QgsRectangle(*self.rect)), crs)

    def zoom_to(self) -> None:
        canvas = self.canvas()
        if canvas is None or self.rect is None or self._band is None:
            return
        self._update_band()
        canvas.setExtent(self._band.asGeometry().boundingBox().buffered(1e-9))
        canvas.refresh()

    # ---- project -----------------------------------------------------------------------------

    def write(self, project: QgsProject, scope: str) -> None:
        if self.rect is None:
            project.removeEntry(scope, PROJECT_KEY)
        else:
            data = {"rect": list(self.rect), "crs": self.crs or ""}
            project.writeEntry(scope, PROJECT_KEY, json.dumps(data))

    def read(self, project: QgsProject, scope: str) -> None:
        text, ok = project.readEntry(scope, PROJECT_KEY, "")
        rect, crs = None, None
        if ok and text:
            try:
                data = json.loads(text)
                rect = QgsRectangle(*[float(v) for v in data["rect"]][:4])
                crs = data.get("crs") or None
            except (ValueError, KeyError, TypeError):
                rect = None
        self.set(rect, crs, notify=False)  # opening a project changes nothing

    def dispose(self) -> None:
        self.stop_drawing()
        canvas = self.canvas()
        if self._band is not None and canvas is not None:
            canvas.scene().removeItem(self._band)
        self._band = None
