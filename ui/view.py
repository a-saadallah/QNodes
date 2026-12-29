"""GraphView: canvas navigation, keyboard shortcuts, cut tool and layer drops."""

from __future__ import annotations

import html
import math

from qgis.PyQt.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from qgis.PyQt.QtGui import QColor, QCursor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from qgis.PyQt.QtWidgets import QGraphicsPathItem, QGraphicsView, QInputDialog, QLabel, QMenu, QMessageBox

from . import theme
from .frames import COLORS, BoxItem, FrameItem
from .help import open_help
from .items import LinkItem, NodeItem, SocketItem
from .scene import GraphScene
from .search import NodeSearch

GROUP_IO = ("qnodes.group_input", "qnodes.group_output")

ZOOM_MIN, ZOOM_MAX = 0.15, 3.0

SHORTCUTS = """\
Shift+A / Tab / double-click   add node
Drag socket → socket            connect (drag from an input to detach)
Drop a link on empty space      add a fitting node
Drag a node onto a link         insert it (hold Alt: just move)
Ctrl + right-drag               cut links
Shift + right-drag · dbl-click  reroute point on links · on a link
Ctrl+Shift+click node           show in viewer (repeat: next output)
Shift+D · Ctrl+C / Ctrl+V       duplicate · copy / paste
Ctrl+G · Ctrl+Alt+G             group selected · ungroup
Ctrl+J · Shift+C                frame around selected · add comment
Double-click group / Tab · U    edit group · back out (up)
M · H · X / Del                 mute · collapse · delete
Home · F                        frame all · frame selected
F11                             full screen (on the screen it is on)
Esc                             stop the running graph · leave full screen
F1                              help (symbols, shortcuts, everything)
Ctrl+Z · Ctrl+Shift+Z           undo · redo
Middle-drag / Alt+drag · wheel  pan · zoom"""


class GraphView(QGraphicsView):
    def __init__(self, scene: GraphScene, parent=None) -> None:
        super().__init__(scene, parent)
        self.gscene = scene
        self.stop_requested = None  # set by the dock: Esc stops a run; returns True when it did
        self.full_screen_requested = None  # set by the dock: F11
        scene.search_opener = self._open_link_search
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet("QGraphicsView { background: #1d1d1d; border: none; }")
        self._pan: QPoint | None = None
        self._cut: QGraphicsPathItem | None = None
        self._reroute_stroke = False  # the right-drag stroke adds reroute points (else cuts)
        self.root_name = "Graph"  # the tab's name, first in the breadcrumbs (set by the dock)
        # Inside a group: where you are, each part clickable to go back out.
        self.crumbs = QLabel(self)
        self.crumbs.setObjectName("QNodesBreadcrumbs")
        self.crumbs.setTextFormat(Qt.TextFormat.RichText)
        self.crumbs.setStyleSheet(
            "QLabel { background: rgba(40,40,40,220); color: #e6e6e6; border: 1px solid #4a4a4a;"
            " border-radius: 4px; padding: 3px 8px; }"
        )
        self.crumbs.linkActivated.connect(self._crumb_clicked)
        self.crumbs.move(8, 8)
        self.crumbs.hide()
        scene.pathChanged.connect(self._path_changed)
        self.centerOn(0, 0)

    def set_graph_scene(self, scene: GraphScene) -> None:
        """Show another graph (each graph has its own scene, undo history and results)."""
        if self._cut is not None:
            self.gscene.removeItem(self._cut)
            self._cut = None
        self._pan = None
        try:
            self.gscene.pathChanged.disconnect(self._path_changed)
        except (TypeError, RuntimeError):
            pass
        self.gscene = scene
        scene.search_opener = self._open_link_search
        scene.pathChanged.connect(self._path_changed)
        self.setScene(scene)
        self.update_breadcrumbs()

    # ---- groups: where you are ----------------------------------------------------

    def update_breadcrumbs(self) -> None:
        names = self.gscene.breadcrumbs()
        if not names:
            self.crumbs.hide()
            return
        parts = [f'<a href="0" style="color:#8ab4ff;">{html.escape(self.root_name)}</a>']
        for i, name in enumerate(names[:-1], start=1):
            parts.append(f'<a href="{i}" style="color:#8ab4ff;">{html.escape(name)}</a>')
        parts.append(f"<b>{html.escape(names[-1])}</b>")
        hint = ' <span style="color:#9a9a9a;">· U: back out</span>'
        self.crumbs.setText(" › ".join(parts) + hint)
        self.crumbs.adjustSize()
        self.crumbs.show()
        self.crumbs.raise_()

    def _crumb_clicked(self, href: str) -> None:
        self.gscene.exit_group(len(self.gscene.path) - int(href))

    def _path_changed(self) -> None:
        self.update_breadcrumbs()
        self.frame()

    def view_state(self) -> tuple:
        return self.transform(), self.mapToScene(self.viewport().rect().center())

    def restore_view_state(self, state: tuple) -> None:
        transform, center = state
        self.setTransform(transform)
        self.centerOn(center)

    # ---- helpers ----------------------------------------------------------------

    def zoom(self) -> float:
        return self.transform().m11()

    def cursor_scene_pos(self) -> QPointF:
        return self.mapToScene(self.mapFromGlobal(QCursor.pos()))

    @staticmethod
    def _event_pos(event) -> QPoint:
        return event.position().toPoint() if hasattr(event, "position") else event.pos()

    def frame(self, only_selected: bool = False) -> None:
        rect = self.gscene.nodes_bounding_rect(only_selected)
        if rect.isNull():
            if only_selected:
                return
            self.resetTransform()
            self.centerOn(0, 0)
            return
        self.fitInView(rect.adjusted(-60, -60, 60, 60), Qt.AspectRatioMode.KeepAspectRatio)
        if self.zoom() > 1.2:
            self.resetTransform()
            self.scale(1.2, 1.2)
            self.centerOn(rect.center())

    def open_search(self, screen_pos: QPoint | None = None, scene_pos: QPointF | None = None) -> None:
        screen_pos = screen_pos or QCursor.pos()
        scene_pos = scene_pos or self.mapToScene(self.mapFromGlobal(screen_pos))
        popup = NodeSearch(self.gscene.registry, parent=self)
        popup.chosen.connect(lambda type_id: self.gscene.add_node(type_id, scene_pos))
        popup.popup(screen_pos)

    def _open_link_search(self, screen_pos, scene_pos: QPointF, origin: SocketItem) -> None:
        sp = screen_pos.toPoint() if hasattr(screen_pos, "toPoint") else screen_pos
        popup = NodeSearch(self.gscene.registry, self.gscene.compatible_filter(origin), parent=self)
        popup.chosen.connect(lambda type_id: self.gscene.add_node_connected(type_id, scene_pos, origin))
        popup.popup(sp)

    # ---- painting ----------------------------------------------------------------

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        painter.fillRect(rect, theme.BACKGROUND)
        step = theme.GRID_STEP
        if self.zoom() < 0.45:
            step *= theme.GRID_MAJOR_EVERY  # fewer dots when zoomed out
        left = math.floor(rect.left() / step) * step
        top = math.floor(rect.top() / step) * step
        size = max(1.2, 1.6 / self.zoom()) if self.zoom() < 1 else 1.6
        painter.setPen(Qt.PenStyle.NoPen)
        major = step * theme.GRID_MAJOR_EVERY
        y = top
        while y < rect.bottom():
            x = left
            while x < rect.right():
                is_major = abs(x % major) < 0.1 and abs(y % major) < 0.1
                painter.setBrush(theme.GRID_DOT_MAJOR if is_major else theme.GRID_DOT)
                painter.drawEllipse(QPointF(x, y), size, size)
                x += step
            y += step

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        if self.gscene.node_items:
            return
        painter.save()
        painter.resetTransform()
        painter.setPen(QColor("#6b6b6b"))
        painter.setFont(theme.ui_font(10))
        painter.drawText(
            self.viewport().rect(),
            int(Qt.AlignmentFlag.AlignCenter),
            "Shift+A to add a node\nor drag layers here from the Layers panel",
        )
        painter.restore()

    # ---- mouse --------------------------------------------------------------------

    def wheelEvent(self, event) -> None:  # noqa: N802
        factor = 1.12 if event.angleDelta().y() > 0 else 1 / 1.12
        z = self.zoom() * factor
        if ZOOM_MIN <= z <= ZOOM_MAX:
            self.scale(factor, factor)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        mods = event.modifiers()
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and mods & Qt.KeyboardModifier.AltModifier
        ):
            self._pan = self._event_pos(event)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        stroke = mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        if event.button() == Qt.MouseButton.RightButton and stroke:
            # Ctrl: cut the links crossed; Shift: a reroute point on each link crossed
            self._reroute_stroke = not mods & Qt.KeyboardModifier.ControlModifier
            start = self.mapToScene(self._event_pos(event))
            path = QPainterPath(start)
            self._cut = QGraphicsPathItem(path)
            color = QColor("#e0c050") if self._reroute_stroke else QColor("#e05050")
            pen = QPen(color, 1.5 / self.zoom(), Qt.PenStyle.DashLine)
            self._cut.setPen(pen)
            self._cut.setZValue(100)
            self.gscene.addItem(self._cut)
            self.setCursor(Qt.CursorShape.CrossCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._pan is not None:
            pos = self._event_pos(event)
            delta = pos - self._pan
            self._pan = pos
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            return
        if self._cut is not None:
            path = self._cut.path()
            path.lineTo(self.mapToScene(self._event_pos(event)))
            self._cut.setPath(path)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._pan is not None:
            self._pan = None
            self.unsetCursor()
            return
        if self._cut is not None:
            cut, self._cut = self._cut, None
            self.gscene.removeItem(cut)
            self.unsetCursor()
            if self._reroute_stroke:
                self.gscene.reroute_links(cut.path())
            else:
                self.gscene.cut_links(cut.path())
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if self.itemAt(self._event_pos(event)) is None:
            self.open_search(
                self.mapToGlobal(self._event_pos(event)), self.mapToScene(self._event_pos(event))
            )
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return  # Ctrl / Shift + right-drag: cut / reroute stroke
        item = self.itemAt(event.pos())
        if isinstance(item, LinkItem) and item.link is not None:
            link, at = item.link, self.mapToScene(event.pos())
            menu = QMenu(self)
            menu.addAction("Add reroute point\tDouble-click", lambda: self.gscene.add_reroute(link, at))
            menu.addAction("Delete link", lambda: self.gscene.delete_link(link))
            menu.exec(event.globalPos())
            return
        while item is not None and not isinstance(item, (NodeItem, BoxItem)):
            item = item.parentItem()
        if isinstance(item, (NodeItem, BoxItem)) and not item.isSelected():
            self.gscene.clearSelection()
            item.setSelected(True)
        scene_pos = self.mapToScene(event.pos())
        menu = QMenu(self)
        if isinstance(item, BoxItem):
            self._box_menu(menu, item)
            menu.exec(event.globalPos())
            return
        menu.addAction("Add node…\tShift+A", lambda: self.open_search(event.globalPos(), scene_pos))
        framing = "Frame selected\tCtrl+J" if self.gscene.selected_nodes() else "Add frame\tCtrl+J"
        menu.addAction(framing, lambda: self.gscene.add_frame(scene_pos))
        menu.addAction("Add comment\tShift+C", lambda: self.gscene.add_comment(scene_pos))
        if self.gscene.selected_nodes():
            menu.addSeparator()
            menu.addAction("Duplicate\tShift+D", self.gscene.duplicate_selected)
            menu.addAction("Mute / unmute\tM", self.gscene.toggle_mute)
            menu.addAction("Collapse / expand\tH", self.gscene.toggle_collapsed)
            menu.addAction("Group\tCtrl+G", self.gscene.group_selected)
            if isinstance(item, NodeItem) and self.gscene.is_group_node(item.node.id):
                menu.addAction("Edit group\tTab", lambda: self.gscene.enter_group(item))
                menu.addAction("Rename group…", lambda: self._rename_group(item))
                menu.addAction("Save to library…", lambda: self.save_to_library(item))
                menu.addAction("Ungroup\tCtrl+Alt+G", self.gscene.ungroup_selected)
            elif isinstance(item, NodeItem) and item.node.type_id in GROUP_IO:
                menu.addAction("Rename group sockets: double-click a name").setEnabled(False)
                menu.addAction("Remove unused group sockets", self.gscene.remove_unused_group_sockets)
            if isinstance(item, NodeItem):
                menu.addAction("Parameters…\tDouble-click", lambda: self.gscene.open_parameters(item))
                menu.addAction("Rename…", item.open_title_editor)
                for sdef in self.gscene.dialog_values(item):
                    menu.addAction(
                        f"Clear {sdef.label.rstrip('…')}",
                        lambda s=sdef: self.gscene.clear_value(item, s),
                    )
                menu.addAction(
                    "Show in viewer\tCtrl+Shift+click", lambda: self.gscene.connect_to_viewer(item)
                )
            menu.addAction("Copy\tCtrl+C", self.gscene.copy_selected)
            menu.addAction("Delete\tX", self.gscene.delete_selected)
        menu.addAction("Paste\tCtrl+V", lambda: self.gscene.paste(scene_pos))
        if self.gscene.path:
            menu.addAction("Back out of group\tU", self.gscene.exit_group)
        unused = self.gscene.unused_groups()
        if unused:
            menu.addAction(f"Remove unused groups ({len(unused)})", self.gscene.remove_unused_groups)
        menu.addSeparator()
        menu.addAction("Frame all\tHome", self.frame)
        menu.addAction("Help\tF1", open_help)
        menu.exec(event.globalPos())

    # ---- keyboard --------------------------------------------------------------------

    def _own_shortcut(self, event) -> bool:
        """Keys the editor uses that QGIS also has (F11 full screen, Ctrl+J zoom to selection)."""
        if self.gscene.focusItem() is not None:
            return False  # typing in a field or comment
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if event.key() == Qt.Key.Key_F11:
            return self.full_screen_requested is not None
        if event.key() == Qt.Key.Key_J and mods == Qt.KeyboardModifier.ControlModifier:
            return True
        return event.key() == Qt.Key.Key_C and mods == Qt.KeyboardModifier.ShiftModifier

    def event(self, event) -> bool:
        # F11 is QGIS' own full screen; while the editor has focus it means the editor's.
        if event.type() == QEvent.Type.ShortcutOverride and self._own_shortcut(event):
            event.accept()
            return True
        return super().event(event)

    def _box_menu(self, menu: QMenu, item: BoxItem) -> None:
        """Right-click on a frame or comment."""
        boxes = self.gscene.selected_boxes() or [item]
        if isinstance(item, FrameItem):
            menu.addAction("Rename…\tDouble-click title", item.open_title_editor)
            menu.addAction("Fit to the nodes inside", lambda: self.gscene.fit_frame(item))
        else:
            menu.addAction("Edit text\tDouble-click", item.start_edit)
        colours = menu.addMenu("Colour")
        for name, hex_ in COLORS.items():
            pix = QPixmap(12, 12)
            pix.fill(QColor(hex_))
            colours.addAction(QIcon(pix), name.capitalize(), lambda n=name: self.gscene.set_color(boxes, n))
        menu.addSeparator()
        menu.addAction("Duplicate\tShift+D", self.gscene.duplicate_selected)
        menu.addAction("Copy\tCtrl+C", self.gscene.copy_selected)
        menu.addAction("Delete\tX", self.gscene.delete_selected)
        if isinstance(item, FrameItem):
            menu.addAction("(Deleting a frame keeps its nodes)").setEnabled(False)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self.gscene.focusItem() is not None:  # typing in an inline editor
            super().keyPressEvent(event)
            return
        key, mods = event.key(), event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        s = self.gscene
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        picked = s.selected_nodes()
        if key == Qt.Key.Key_U and not ctrl and not alt:
            s.exit_group()  # up: out of the group (like Houdini)
        elif key == Qt.Key.Key_Tab and ctrl:
            super().keyPressEvent(event)  # Ctrl+Tab belongs to QGIS
            return
        elif key == Qt.Key.Key_Tab and len(picked) == 1 and s.is_group_node(picked[0].node.id):
            s.enter_group(picked[0])
        elif (key == Qt.Key.Key_A and shift and not ctrl) or key == Qt.Key.Key_Tab:
            self.open_search()
        elif key == Qt.Key.Key_J and ctrl:
            s.add_frame(self.cursor_scene_pos())
        elif key == Qt.Key.Key_C and shift and not ctrl:
            s.add_comment(self.cursor_scene_pos())
        elif key == Qt.Key.Key_G and ctrl and alt:
            s.ungroup_selected()
        elif key == Qt.Key.Key_G and ctrl:
            s.group_selected()
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace, Qt.Key.Key_X) and not ctrl:
            s.delete_selected()
        elif key == Qt.Key.Key_D and shift:
            s.duplicate_selected()
        elif key == Qt.Key.Key_C and ctrl:
            s.copy_selected()
        elif key == Qt.Key.Key_V and ctrl:
            s.paste(self.cursor_scene_pos())
        elif key == Qt.Key.Key_Z and ctrl:
            (s.undo_stack.redo if shift else s.undo_stack.undo)()
        elif key == Qt.Key.Key_Y and ctrl:
            s.undo_stack.redo()
        elif key == Qt.Key.Key_A and ctrl:
            for item in s.node_items.values():
                item.setSelected(True)
        elif key == Qt.Key.Key_M and not ctrl:
            s.toggle_mute()
        elif key == Qt.Key.Key_H and not ctrl:
            s.toggle_collapsed()
        elif key == Qt.Key.Key_Home:
            self.frame()
        elif key == Qt.Key.Key_F1:
            open_help()
        elif key == Qt.Key.Key_F11 and self.full_screen_requested is not None:
            self.full_screen_requested()
        elif key == Qt.Key.Key_F and not ctrl:
            self.frame(only_selected=True)
        elif key == Qt.Key.Key_Escape and self.stop_requested is not None and self.stop_requested():
            pass  # stopped the running graph
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def save_to_library(self, item: NodeItem, choose=None, confirm=None) -> str | None:
        """Right-click › Save to library…: your library, or the team library when one is set.
        `choose(names)` / `confirm(path)` replace the questions in tests."""
        from ..qgis_nodes import group_library

        folders = group_library.folders()
        if len(folders) > 1:
            names = [label for label, _ in folders]
            if choose is None:
                picked, ok = QInputDialog.getItem(
                    self, "Save to library", "Save the group to:", names, 0, False
                )
                picked = picked if ok else None
            else:
                picked = choose(names)
            if not picked:
                return None
            folder = dict(folders)[picked]
        else:
            folder = folders[0][1]
        try:
            return self.gscene.save_group_to_library(item, folder)
        except FileExistsError as exc:
            path = str(exc)
            if confirm is not None:
                ok = confirm(path)
            else:
                ok = (
                    QMessageBox.question(
                        self, "Save to library", f"{path}\nholds another group of this name. Replace it?"
                    )
                    == QMessageBox.StandardButton.Yes
                )
            return self.gscene.save_group_to_library(item, folder, overwrite=True) if ok else None
        except OSError as exc:
            QMessageBox.warning(self, "Save to library", f"Could not save the group:\n{exc}")
            return None

    def _rename_group(self, item: NodeItem) -> None:
        name, ok = QInputDialog.getText(self, "Rename group", "Group name:", text=item.node_type.label)
        if ok:
            self.gscene.rename_group(item, name)

    def focusNextPrevChild(self, next_: bool) -> bool:  # noqa: N802
        return False  # keep Tab for the add-node search

    # ---- drag & drop layers from the QGIS Layers panel / browser ------------------------

    def _decode_layers(self, mime) -> list[tuple[str, str]]:
        try:
            from qgis.core import QgsMimeDataUtils, QgsProject
        except ImportError:
            return []
        if not QgsMimeDataUtils.isUriList(mime):
            return []
        out = []
        for uri in QgsMimeDataUtils.decodeUriList(mime):
            layer_id = getattr(uri, "layerId", "")
            ref = layer_id if layer_id and QgsProject.instance().mapLayer(layer_id) else uri.uri
            if uri.layerType in ("vector", "raster", "pointcloud") and ref:
                out.append((uri.layerType, ref))
        return out

    @staticmethod
    def _accept_copy(event) -> None:
        """Take a layer as a copy, never as a move: the Layers panel drags with "move" by
        default, and after a move it deletes the layer from the tree (and the project).
        A drag that offers no copy is answered with "ignore", so the source keeps the layer."""
        copy = Qt.DropAction.CopyAction
        event.setDropAction(copy if event.possibleActions() & copy else Qt.DropAction.IgnoreAction)
        event.accept()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._decode_layers(event.mimeData()):
            self._accept_copy(event)
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._decode_layers(event.mimeData()):
            self._accept_copy(event)
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        layers = self._decode_layers(event.mimeData())
        if not layers:
            super().dropEvent(event)
            return
        pos = self.mapToScene(self._event_pos(event))
        for i, (layer_type, ref) in enumerate(layers):
            self.gscene.add_layer_input(layer_type, ref, QPointF(pos.x(), pos.y() + i * 110))
        self._accept_copy(event)
