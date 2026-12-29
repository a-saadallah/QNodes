"""GraphScene: the editor's controller.

Owns the Graph model, creates and updates the items, and records every edit
for undo/redo. Undo uses whole-graph snapshots: simple and reliable, and a
graph is small (a few KB of JSON).
"""

from __future__ import annotations

import copy
import uuid
from typing import Any, Callable

from qgis.PyQt.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation, pyqtSignal
from qgis.PyQt.QtGui import QPainterPath
from qgis.PyQt.QtWidgets import QApplication, QFileDialog, QGraphicsScene, QMenu

from ..core import fields, layout, nodegroups, pdalpipe
from ..core.engine import NodeResult, Status
from ..core.graph import COMMENT, FRAME, Frame, Graph, GraphError, Link
from ..core.registry import NodeRegistry
from ..core.sockets import SocketDef, SocketType, can_link
from .frames import BoxItem, CommentItem, FrameItem, fit_rect, make_item
from .items import REROUTE_SIZE, LinkItem, NodeItem, RerouteItem, SocketItem

try:  # Qt5: QtWidgets, Qt6: QtGui
    from qgis.PyQt.QtWidgets import QUndoCommand, QUndoStack
except ImportError:  # pragma: no cover
    from qgis.PyQt.QtGui import QUndoCommand, QUndoStack

T = SocketType
VIEWER_TYPE_ID = "qnodes.viewer"
LAYER_INPUTS = {
    "vector": "qnodes.vector_input",
    "raster": "qnodes.raster_input",
    "pointcloud": "qnodes.pointcloud_input",
}
CLIPBOARD_MIME = "application/x-qnodes-graph"
LAYER_SOCKET_TYPES = (SocketType.VECTOR, SocketType.ANY)


class LayerProvider:
    """Where layer pickers get their layers. The default reads the QGIS project."""

    def layers(self, layer_type: str) -> list[tuple[str, str]]:
        from qgis.core import QgsMapLayerType, QgsProject

        wanted = {
            "vector": QgsMapLayerType.VectorLayer,
            "raster": QgsMapLayerType.RasterLayer,
            "pointcloud": QgsMapLayerType.PointCloudLayer,
            "mesh": QgsMapLayerType.MeshLayer,
        }.get(layer_type)
        out = []
        for lid, layer in QgsProject.instance().mapLayers().items():
            if wanted is None or layer.type() == wanted:
                out.append((lid, layer.name()))
        return sorted(out, key=lambda x: x[1].lower())

    def name(self, ref: str) -> str:
        from qgis.core import QgsProject

        layer = QgsProject.instance().mapLayer(ref)
        if layer is not None:
            return layer.name()
        return ref.replace("\\", "/").rsplit("/", 1)[-1]


class SnapshotCommand(QUndoCommand):
    def __init__(self, scene: GraphScene, before: dict, after: dict, text: str, affects: bool) -> None:
        super().__init__(text)
        self.scene, self.before, self.after, self.affects = scene, before, after, affects
        self._first = True

    def redo(self) -> None:
        if self._first:  # already applied when the command was pushed
            self._first = False
            return
        self.scene.restore(self.after, self.affects)

    def undo(self) -> None:
        self.scene.restore(self.before, self.affects)


MAKE_ROOM_KEY = "qnodes/make_room"  # Settings › Editor: other nodes move out of the way


class GraphScene(QGraphicsScene):
    # True when the change can alter results (re-run), False for layout only.
    graphEdited = pyqtSignal(bool)  # noqa: N815
    runNodeRequested = pyqtSignal(list)  # noqa: N815  ids in the flattened graph (see nodegroups)
    pathChanged = pyqtSignal()  # noqa: N815  entered or left a group
    message = pyqtSignal(str)

    def __init__(self, registry: NodeRegistry, layer_provider: LayerProvider | None = None, parent=None):
        super().__init__(parent)
        self.base_registry = registry
        self.layers = layer_provider or LayerProvider()
        self.root = Graph(registry)  # the whole graph file; `graph` is the part shown
        self.path: list[str] = []  # group nodes entered, from the top graph inwards
        # Last run's results, by id in the flattened graph ("<group node>/<inner node>").
        self.results: dict[str, NodeResult] = {}
        self.node_items: dict[str, NodeItem] = {}
        self.link_items: dict[Link, LinkItem] = {}
        self.frame_items: dict[str, BoxItem] = {}  # frames and comments
        # While a frame is dragged: (the dragged item, its last position, items it carries along).
        self._carry: tuple[Any, QPointF, list] | None = None
        self._carrying = False
        self.undo_stack = QUndoStack(self)
        self._pending: dict | None = None  # snapshot taken by begin_edit()
        self._drag: dict[str, Any] | None = None  # link drag state
        self._moved = False
        # A node dragged onto a link: (node id, link, input name, output name), shown highlighted.
        self._insert: tuple[str, Link, str, str] | None = None
        self._animating = False  # nodes sliding out of the way (see _move_nodes)
        self._anim: QVariantAnimation | None = None
        self._slides: list = []
        self._mouse_drag = self._alt = False  # set while a mouse move is handled
        self._viewer_cycle: dict[str, int] = {}
        self.search_opener: Callable[..., None] | None = None  # set by the view
        # What each node output looked like in the last run (fields, bands, ...):
        # (node id, output name) -> qgis_nodes.schemas.Schema (or a list of them).
        self.schemas: dict[tuple[str, str], Any] = {}
        self.qgis_iface = None  # set by the dock; None in tests
        self._map_tool = None
        self.setSceneRect(QRectF(-20000, -20000, 40000, 40000))
        self.setItemIndexMethod(QGraphicsScene.ItemIndexMethod.NoIndex)

    # =========================================================================
    # model <-> items
    # =========================================================================

    # ---- the shown graph: the top graph or the inside of a group ----------------------

    @property
    def graph(self) -> Graph:
        g = self.root
        for nid in self.path:
            node = g.nodes.get(nid)
            gid = nodegroups.group_id_of(node.type_id) if node is not None else None
            if gid is None or gid not in g.groups:
                break
            g = g.groups[gid].graph
        return g

    @graph.setter
    def graph(self, value: Graph) -> None:
        self.root, self.path = value.root, []

    @property
    def registry(self):
        """Node types as the shown graph sees them (with its groups, Group Input / Output)."""
        return self.graph.registry

    def _valid_path(self, path: list[str]) -> list[str]:
        g, out = self.root, []
        for nid in path:
            node = g.nodes.get(nid)
            gid = nodegroups.group_id_of(node.type_id) if node is not None else None
            if gid is None or gid not in g.groups:
                break
            out.append(nid)
            g = g.groups[gid].graph
        return out

    @property
    def prefix(self) -> str:
        """Ids of the shown nodes in the flattened graph start with this."""
        return nodegroups.flat_prefix(self.path)

    def flat_id(self, node_id: str) -> str:
        return self.prefix + node_id

    def breadcrumbs(self) -> list[str]:
        """Names from the top graph inwards: the groups entered."""
        names, g = [], self.root
        for nid in self.path:
            node = g.nodes[nid]
            group = g.groups[nodegroups.group_id_of(node.type_id)]
            names.append(node.label or group.name)
            g = group.graph
        return names

    def set_path(self, path: list[str]) -> None:
        path = self._valid_path(path)
        if path == self.path:
            return
        self.path = path
        self._viewer_cycle.clear()
        self._rebuild()
        self.apply_results(self.results)
        self.pathChanged.emit()

    def set_graph(self, graph: Graph) -> None:
        self.graph = graph
        self.schemas.clear()  # they describe the previous graph's results
        self.results = {}
        self.undo_stack.clear()
        self._rebuild()
        self.pathChanged.emit()

    def snapshot(self) -> dict:
        return {"graph": copy.deepcopy(self.root.to_dict()), "path": list(self.path)}

    def restore(self, data: dict, affects: bool = True) -> None:
        selected = {i.node.id for i in self.selected_nodes()}
        old_path = self.path
        self.root = Graph.from_dict(copy.deepcopy(data["graph"]), self.base_registry)
        self.path = self._valid_path(data.get("path", []))
        self._rebuild()
        self.apply_results(self.results)
        if self.path != old_path:
            self.pathChanged.emit()
        for nid in selected:
            if nid in self.node_items:
                self.node_items[nid].setSelected(True)
        self.graphEdited.emit(affects)

    def _rebuild(self) -> None:
        self.finish_animation()
        self._drag = None
        self._insert = None
        self.clear()
        self.node_items.clear()
        self.link_items.clear()
        self.frame_items.clear()
        self._carry = None
        for frame in self.graph.frames.values():
            self._create_frame_item(frame)
        for node in self.graph.nodes.values():
            self._create_node_item(node)
        for link in self.graph.links:
            self._create_link_item(link)
        self._refresh_linked_inputs()

    def _create_node_item(self, node) -> NodeItem:
        node_type = self.registry.get(node.type_id) if node.type_id in self.registry else None
        item = (RerouteItem if node.type_id == nodegroups.REROUTE else NodeItem)(node, node_type)
        self.addItem(item)
        self.node_items[node.id] = item
        item.relayout()
        return item

    def _create_frame_item(self, frame: Frame) -> BoxItem:
        item = make_item(frame)
        self.addItem(item)
        self.frame_items[frame.id] = item
        return item

    def _create_link_item(self, link: Link) -> LinkItem | None:
        a = self.node_items.get(link.from_node)
        b = self.node_items.get(link.to_node)
        if a is None or b is None:
            return None
        sa, sb = a.socket(True, link.from_socket), b.socket(False, link.to_socket)
        if sa is None or sb is None:
            return None  # missing node type: the link stays in the model only
        item = LinkItem(sa, sb, link)
        self.addItem(item)
        self.link_items[link] = item
        return item

    def _refresh_linked_inputs(self, node_ids: set[str] | None = None) -> None:
        """Linked inputs hide their value field; relayout the affected nodes."""
        ids = node_ids if node_ids is not None else set(self.node_items)
        for nid in ids:
            item = self.node_items.get(nid)
            if item is None:
                continue
            linked = {lnk.to_socket for lnk in self.graph.incoming(nid)}
            if linked != item.linked_inputs or node_ids is None:
                item.linked_inputs = linked
                item.relayout()
        self._sync_links()

    def update_reroutes(self) -> None:
        """Reroute points take the type of what arrives (colour, which links fit)."""
        for nid, item in self.node_items.items():
            if isinstance(item, RerouteItem):
                item.set_passes(nodegroups.reroute_def(self.graph, nid))

    def update_formulas(self) -> None:
        """Field nodes show the expression they make, PDAL pipeline nodes their stages
        (known before any run)."""
        for nid, item in self.node_items.items():
            if item.node.type_id in fields.FIELD_TYPES:
                text = fields.preview(self.graph, nid)
            elif item.node.type_id in pdalpipe.PIPELINE_IDS:
                text = pdalpipe.preview(self.graph, nid)  # the PDAL stages so far
            else:
                continue
            if text != item.formula:
                item.formula = text
                item.relayout()
        self.update_field_layers()

    def _sync_links(self) -> None:
        """Recreate link items so they attach to the (re-created) sockets."""
        self.update_reroutes()
        self.update_formulas()
        for li in list(self.link_items.values()):
            self.removeItem(li)
        self.link_items.clear()
        for link in self.graph.links:
            self._create_link_item(link)

    def node_moved(self, item: NodeItem) -> None:
        if not self._animating:  # nodes sliding out of the way are no move by the user
            self._moved = True
        nid = item.node.id
        for link, li in self.link_items.items():
            if nid in (link.from_node, link.to_node):
                li.update_path()
        if self._carrying:  # carried along by a frame
            return
        self._carry_step(item)
        if not self._animating:  # a sliding node must not clear the link the user is aiming at
            self._find_insert(item)

    # ---- frames and comments: moving, carrying what is inside -------------------------

    def box_moved(self, item: BoxItem) -> None:
        if not self._animating:
            self._moved = True
        if not self._carrying:
            self._carry_step(item)

    def box_resized(self, item: BoxItem) -> None:
        self._moved = True

    def box_contents(self, box: BoxItem) -> list:
        """What a frame carries: nodes whose middle is inside, frames and comments wholly inside."""
        if not isinstance(box, FrameItem):
            return []
        area = box.area()
        out: list = [i for i in self.node_items.values() if area.contains(i.sceneBoundingRect().center())]
        out += [b for b in self.frame_items.values() if b is not box and area.contains(b.area())]
        return out

    def _start_carry(self) -> None:
        """A drag starts: selected frames take along what is inside them (and not selected)."""
        self._carry = None
        grabber = self.mouseGrabberItem()
        if grabber is None or not grabber.isSelected():
            return
        if not grabber.flags() & grabber.GraphicsItemFlag.ItemIsMovable:
            return
        moving = set(self.selectedItems())
        carried: list = []
        for box in self.selected_boxes():
            for item in self.box_contents(box):
                if item not in moving and item not in carried:
                    carried.append(item)
        if carried:
            self._carry = (grabber, grabber.pos(), carried)

    def _carry_step(self, item) -> None:
        if self._carry is None or item is not self._carry[0]:
            return
        leader, last, carried = self._carry
        delta = item.pos() - last
        self._carry = (leader, QPointF(item.pos()), carried)
        if delta.isNull():
            return
        self._carrying = True
        try:
            for other in carried:
                other.moveBy(delta.x(), delta.y())
        finally:
            self._carrying = False

    def mousePressEvent(self, event) -> None:  # noqa: N802
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._start_carry()

    # ---- dropping a node onto a link ---------------------------------------------------

    def insert_sockets(self, node_id: str, link: Link) -> tuple[str, str] | None:
        """The input and output of a node that fit into `link` (source -> input,
        output -> target), or None. Same types are preferred over generic ones."""
        node = self.graph.nodes.get(node_id)
        src_node, dst_node = self.graph.nodes.get(link.from_node), self.graph.nodes.get(link.to_node)
        if node is None or src_node is None or dst_node is None or node.type_id not in self.registry:
            return None
        if src_node.type_id not in self.registry or dst_node.type_id not in self.registry:
            return None
        node_type = self.registry.get(node.type_id)
        try:
            src = self.registry.get(src_node.type_id).output(link.from_socket)
            dst = self.registry.get(dst_node.type_id).input(link.to_socket)
        except KeyError:
            return None
        inputs = [
            (s.type != src.type, bool(s.meta.get("advanced")), i, s)
            for i, s in enumerate(node_type.inputs)
            if can_link(src, s)
        ]
        outputs = [
            (o.type != src.type and o.type != dst.type, i, o)
            for i, o in enumerate(node_type.outputs)
            if can_link(o, dst)
        ]
        if not inputs or not outputs:
            return None
        return min(inputs, key=lambda x: x[:3])[3].name, min(outputs, key=lambda x: x[:2])[2].name

    def _find_insert(self, item: NodeItem) -> None:
        """While one unconnected node is dragged with the mouse, highlight the link it would
        be inserted into (Alt: never insert)."""
        found = None
        dragging, alt = self._mouse_drag, self._alt
        nid = item.node.id
        if (
            dragging
            and not alt
            and item.isSelected()
            and len(self.selected_nodes()) == 1
            and not self.graph.incoming(nid)
            and not self.graph.outgoing(nid)
        ):
            rect = item.sceneBoundingRect()
            centre = rect.center()
            best = None
            for link, li in self.link_items.items():
                if not li.path().intersects(rect):
                    continue
                sockets = self.insert_sockets(nid, link)
                if sockets is None:
                    continue
                path = li.path()
                distance = min((path.pointAtPercent(t / 20) - centre).manhattanLength() for t in range(21))
                if best is None or distance < best[0]:
                    best = (distance, (nid, link, *sockets))
            found = best[1] if best else None
        if found != self._insert:
            self._set_insert_hint(False)
            self._insert = found
            self._set_insert_hint(True)

    def _set_insert_hint(self, on: bool) -> None:
        if self._insert is not None:
            li = self.link_items.get(self._insert[1])
            if li is not None:
                li.insert_hint = on
                li.update()

    def _apply_insert(self, insert: tuple[str, Link, str, str]) -> bool:
        nid, link, in_name, out_name = insert
        if link not in self.graph.links or nid not in self.graph.nodes:
            return False
        if self.graph.incoming(nid) or self.graph.outgoing(nid):
            return False
        self.graph.remove_link(link)
        try:
            self.graph.connect(link.from_node, link.from_socket, nid, in_name)
            self.graph.connect(nid, out_name, link.to_node, link.to_socket)
        except GraphError as exc:
            self.show_message(str(exc))
            return False
        self._refresh_linked_inputs({nid, link.to_node})
        return True

    # ---- making room: nodes never end up on top of each other ---------------------------

    @staticmethod
    def make_room_enabled() -> bool:
        """Settings › Editor › Make room for nodes (default on)."""
        from qgis.core import QgsSettings

        return str(QgsSettings().value(MAKE_ROOM_KEY, "true")).lower() in ("true", "1")

    def _rects(self) -> dict[str, layout.Rect]:
        out = {}
        for nid, item in self.node_items.items():
            if isinstance(item, RerouteItem):
                continue  # small, sits on links: never pushes nodes away
            r = item.sceneBoundingRect()
            out[nid] = (r.x(), r.y(), r.width(), r.height())
        return out

    def _settle(self, fixed, extra: dict[str, tuple[float, float]] | None = None) -> None:
        """Push nodes out from under `fixed` (just placed, they stay); `extra`: moves
        already decided (insert gap). Changes the model now; the nodes slide there."""
        if not self.make_room_enabled():
            return
        rects = self._rects()
        fixed = [nid for nid in fixed if nid in rects]
        moves = dict(extra or {})
        for nid, (x, y) in moves.items():
            rects[nid] = (x, y, rects[nid][2], rects[nid][3])
        moves.update(layout.make_room(rects, [*fixed, *moves]))
        self._move_nodes(moves)

    def _make_room_for_insert(self, insert: tuple[str, Link, str, str]) -> None:
        nid, link = insert[0], insert[1]
        rects = self._rects()
        src, dst = link.from_node, link.to_node
        extra = {}
        if src in rects and dst in rects and nid in rects and rects[src][0] < rects[dst][0]:
            downstream = {dst} | self.graph.downstream(dst)
            extra = layout.insert_offset(rects, nid, src, dst, downstream)
        self._settle([nid], extra)

    def _move_nodes(self, moves: dict[str, tuple[float, float]]) -> None:
        """Move nodes (top-left of their outline) in the model at once, on screen smoothly."""
        self.finish_animation()
        slides = []
        for nid, (x, y) in moves.items():
            item = self.node_items.get(nid)
            if item is None:
                continue
            r = item.sceneBoundingRect()
            start = item.pos()
            end = QPointF(start.x() + x - r.x(), start.y() + y - r.y())
            item.node.position = (round(end.x(), 1), round(end.y(), 1))
            slides.append((item, start, QPointF(*item.node.position)))
        if not slides:
            return
        anim = QVariantAnimation(self)
        anim.setDuration(160)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)

        def step(t) -> None:
            self._animating = True
            try:
                for item, a, b in slides:
                    item.setPos(a + (b - a) * float(t))
            finally:
                self._animating = False

        anim.valueChanged.connect(step)
        anim.finished.connect(lambda: step(1.0))
        self._slides, self._anim = slides, anim
        anim.start()

    def _place_clear(self, node_ids: list[str], frame_ids: list[str] | None = None) -> None:
        """Pasted or duplicated nodes go below what they would cover, keeping their layout
        (pasted frames and comments go along)."""
        if not self.make_room_enabled() or not node_ids:
            return
        rects = self._rects()
        dy = layout.free_offset(rects, node_ids)
        if dy:
            for nid in node_ids:
                item = self.node_items[nid]
                item.setPos(item.pos() + QPointF(0, dy))
                item.node.position = (round(item.pos().x(), 1), round(item.pos().y(), 1))
            for fid in frame_ids or []:
                box = self.frame_items[fid]
                box.setPos(box.pos() + QPointF(0, dy))
                box.frame.rect = box.model_rect()
            self._moved = False

    def finish_animation(self) -> None:
        """Put sliding nodes where they go now (before reading positions, rebuilding, tests)."""
        anim, self._anim = getattr(self, "_anim", None), None
        if anim is None:
            return
        anim.stop()
        self._animating = True
        try:
            for item, _, end in getattr(self, "_slides", []):
                if item.scene() is self:
                    item.setPos(end)
        finally:
            self._animating = False
        self._slides = []

    # =========================================================================
    # recording edits
    # =========================================================================

    def begin_edit(self) -> None:
        if self._pending is None:
            self._pending = self.snapshot()

    def end_edit(self, text: str, affects: bool = True) -> None:
        before, self._pending = self._pending, None
        if before is None:
            return
        after = self.snapshot()
        if after != before:
            self.undo_stack.push(SnapshotCommand(self, before, after, text, affects))
            self.graphEdited.emit(affects)

    def cancel_edit(self) -> None:
        self._pending = None

    def _edit(self, text: str, fn: Callable[[], Any], affects: bool = True) -> Any:
        self.begin_edit()
        try:
            result = fn()
        except Exception:
            self.cancel_edit()
            raise
        self.end_edit(text, affects)
        return result

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        # Read before the move reaches the nodes: is a node dragged with the mouse, Alt held?
        self._mouse_drag = bool(event.buttons() & Qt.MouseButton.LeftButton)
        self._alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        try:
            super().mouseMoveEvent(event)
        finally:
            self._mouse_drag = False

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        self._carry = None
        self.finish_animation()
        insert, self._insert = self._insert, None
        if insert is not None:
            li = self.link_items.get(insert[1])
            if li is not None:
                li.insert_hint = False
        if not self._moved:
            return
        self._moved = False
        before = self.snapshot()  # the model still has the old positions
        changed = False
        for item in self.node_items.values():
            pos = (round(item.pos().x(), 1), round(item.pos().y(), 1))
            if tuple(item.node.position) != pos:
                item.node.position = pos
                changed = True
        for box in self.frame_items.values():
            if tuple(box.frame.rect) != box.model_rect():
                box.frame.rect = box.model_rect()
                changed = True
        inserted = False
        if insert is not None:
            try:
                inserted = self._apply_insert(insert)
            except Exception:
                self.restore(before)
                raise
        if inserted:
            self._make_room_for_insert(insert)
        elif changed:
            self._settle([i.node.id for i in self.selected_nodes()])
        if changed or inserted:
            text = "Insert node" if inserted else "Move"
            self.undo_stack.push(SnapshotCommand(self, before, self.snapshot(), text, inserted))
            self.graphEdited.emit(inserted)

    # =========================================================================
    # editing operations
    # =========================================================================

    def selected_nodes(self) -> list[NodeItem]:
        return [i for i in self.selectedItems() if isinstance(i, NodeItem)]

    def selected_boxes(self) -> list[BoxItem]:
        """Selected frames and comments."""
        return [i for i in self.selectedItems() if isinstance(i, BoxItem)]

    # ---- frames and comments ------------------------------------------------------------

    def add_frame(self, pos: QPointF | None = None, edit_title: bool = True) -> FrameItem:
        """A frame around the selected nodes (and frames / comments), else an empty one at `pos`."""
        picked = self.selected_nodes() + self.selected_boxes()
        if picked:
            around = QRectF()
            for item in picked:
                around = around.united(item.area() if isinstance(item, BoxItem) else item.sceneBoundingRect())
            rect = fit_rect(around)
        else:
            at = pos or QPointF(0, 0)
            rect = QRectF(at.x(), at.y(), 320, 200)

        def do():
            frame = Frame(FRAME, rect=(rect.x(), rect.y(), rect.width(), rect.height()))
            frame.rect = tuple(round(v, 1) for v in frame.rect)
            self.graph.frames[frame.id] = frame
            item = self._create_frame_item(frame)
            self.clearSelection()
            item.setSelected(True)
            return item

        item = self._edit("Add frame", do, affects=False)
        if edit_title:
            item.open_title_editor()
        return item

    def add_comment(self, pos: QPointF, edit: bool = True) -> CommentItem:
        def do():
            frame = Frame(COMMENT, rect=(round(pos.x(), 1), round(pos.y(), 1), 220.0, 40.0))
            self.graph.frames[frame.id] = frame
            item = self._create_frame_item(frame)
            frame.rect = item.model_rect()
            self.clearSelection()
            item.setSelected(True)
            return item

        item = self._edit("Add comment", do, affects=False)
        if edit:
            item.start_edit()
        return item

    def set_frame(self, frame_id: str, undo_text: str = "Edit frame", **changes: Any) -> None:
        """Change a frame or comment: title, text, color or rect."""
        item = self.frame_items.get(frame_id)
        frame = self.graph.frames.get(frame_id)
        if item is None or frame is None:
            return

        def do():
            for key, value in changes.items():
                setattr(frame, key, value)
            item.sync()
            frame.rect = item.model_rect()  # a comment's height follows its text

        self._edit(undo_text, do, affects=False)

    def set_color(self, items: list[BoxItem], color: str) -> None:
        def do():
            for item in items:
                item.frame.color = color
                item.update()

        self._edit("Colour", do, affects=False)

    def fit_frame(self, item: FrameItem) -> None:
        """Fit a frame tightly around the nodes inside it."""
        inside = [i for i in self.box_contents(item) if isinstance(i, NodeItem)]
        if not inside:
            return
        around = QRectF()
        for node in inside:
            around = around.united(node.sceneBoundingRect())
        r = fit_rect(around)
        self.set_frame(item.frame.id, "Fit frame", rect=(r.x(), r.y(), r.width(), r.height()))

    def add_node(self, type_id: str, pos: QPointF, values: dict | None = None) -> NodeItem:
        def do():
            node = self.graph.add_node(type_id, position=(round(pos.x(), 1), round(pos.y(), 1)))
            if values:
                node.values.update(values)
            item = self._create_node_item(node)
            self.clearSelection()
            item.setSelected(True)
            self._settle([node.id])
            return item

        label = self.registry.get(type_id).label
        return self._edit(f"Add {label}", do)

    def add_layer_input(self, layer_type: str, ref: str, pos: QPointF) -> NodeItem | None:
        type_id = LAYER_INPUTS.get(layer_type)
        if type_id is None or type_id not in self.registry:
            return None
        return self.add_node(type_id, pos, {"layer": ref})

    def delete_selected(self) -> None:
        nodes = self.selected_nodes()
        links = [i.link for i in self.selectedItems() if isinstance(i, LinkItem) and i.link]
        boxes = self.selected_boxes()
        if not nodes and not links and not boxes:
            return

        def do():
            for box in boxes:
                self.graph.frames.pop(box.frame.id, None)
            for link in links:
                self.graph.disconnect(link.to_node, link.to_socket)
            bridges = self._reroute_bridges({item.node.id for item in nodes})
            for item in nodes:
                self.graph.remove_node(item.node.id)
            for bridge in bridges:
                try:
                    self.graph.connect(*bridge)
                except GraphError:
                    pass
            self._rebuild()

        self._edit("Delete", do)

    def _reroute_bridges(self, deleted: set[str]) -> list[tuple[str, str, str, str]]:
        """Deleting reroute points keeps the links through them: (from, socket, to, socket)."""
        g = self.graph
        out = []
        for nid in deleted:
            if nid not in g.nodes or g.nodes[nid].type_id != nodegroups.REROUTE:
                continue
            src, seen = g.links_into(nid, nodegroups.REROUTE_IN), {nid}
            while src and src[0].from_node in deleted and src[0].from_node not in seen:
                if g.nodes[src[0].from_node].type_id != nodegroups.REROUTE:
                    break
                seen.add(src[0].from_node)
                src = g.links_into(src[0].from_node, nodegroups.REROUTE_IN)
            if not src or src[0].from_node in deleted:
                continue
            for link in g.outgoing(nid):
                if link.to_node not in deleted:
                    out.append((src[0].from_node, src[0].from_socket, link.to_node, link.to_socket))
        return out

    def delete_link(self, link: Link) -> None:
        def do():
            self.graph.remove_link(link)
            self._refresh_linked_inputs({link.to_node})

        self._edit("Delete link", do)

    # ---- reroute points -------------------------------------------------------------------

    def add_reroute(self, link: Link, pos: QPointF) -> NodeItem | None:
        """A reroute point on `link` at `pos`."""
        made = self.add_reroutes([(link, pos)], "Add reroute point")
        return made[0] if made else None

    def add_reroutes(self, spots: list[tuple[Link, QPointF]], text: str = "Add reroute points") -> list:
        spots = [(link, pos) for link, pos in spots if link in self.graph.links]
        if not spots:
            return []

        def do():
            made = []
            w, h = REROUTE_SIZE
            for link, pos in spots:
                node = self.graph.add_node(
                    nodegroups.REROUTE, position=(round(pos.x() - w / 2, 1), round(pos.y() - h / 2, 1))
                )
                self.graph.remove_link(link)
                self.graph.connect(link.from_node, link.from_socket, node.id, nodegroups.REROUTE_IN)
                self.graph.connect(node.id, nodegroups.REROUTE_OUT, link.to_node, link.to_socket)
                made.append(node.id)
            self._rebuild()
            self.clearSelection()
            for nid in made:
                self.node_items[nid].setSelected(True)
            return [self.node_items[nid] for nid in made]

        return self._edit(text, do, affects=False)

    def reroute_links(self, path: QPainterPath) -> list:
        """Shift + right-drag: a reroute point where the stroke crosses each link."""
        points = [path.pointAtPercent(i / 200) for i in range(201)] if path.length() > 0 else []
        spots = []
        for link, item in self.link_items.items():
            shape = item.shape()
            hit = next((p for p in points if shape.contains(p)), None)
            if hit is not None:
                spots.append((link, hit))
        return self.add_reroutes(spots)

    def _copy_data(self, items: list[NodeItem], boxes: list[BoxItem] | None = None) -> dict:
        ids = {i.node.id for i in items}
        data = self.graph.to_dict()
        data["frames"] = [b.frame.to_dict() for b in boxes or []]
        data["nodes"] = [n for n in data["nodes"] if n["id"] in ids]
        data["links"] = [
            lnk
            for lnk in data["links"]
            if lnk["from"].split(".")[0] in ids and lnk["to"].split(".")[0] in ids
        ]
        used = nodegroups.groups_used(self.root.groups, [n["type"] for n in data["nodes"]])
        if used:
            data["groups"] = {gid: self.root.groups[gid].to_dict() for gid in used}
        data.pop("meta", None)
        return copy.deepcopy(data)

    def _paste_data(self, data: dict, offset: QPointF | None = None, at: QPointF | None = None) -> None:
        data = dict(data)
        data.setdefault("nodes", [])
        frames = [Frame.from_dict(f) for f in data.get("frames") or []]
        if not data["nodes"] and not frames:
            return

        def do():
            nodegroups.add_groups(self.root, data.get("groups") or {})
            remap = {n["id"]: uuid.uuid4().hex[:12] for n in data["nodes"]}
            xs = [n["position"][0] for n in data["nodes"]] + [f.rect[0] for f in frames]
            ys = [n["position"][1] for n in data["nodes"]] + [f.rect[1] for f in frames]
            shift = offset or QPointF(0, 0)
            if at is not None:
                shift = QPointF(at.x() - min(xs), at.y() - min(ys))
            self.clearSelection()
            new_ids = []
            for n in data["nodes"]:
                n = copy.deepcopy(n)
                n["id"] = remap[n["id"]]
                n["position"] = [n["position"][0] + shift.x(), n["position"][1] + shift.y()]
                if n["type"] not in self.registry or nodegroups.inside_itself(self.graph, n["type"]):
                    continue
                node = self.graph.add_node(
                    n["type"], id=n["id"], position=tuple(n["position"]), values=n.get("values", {})
                )
                node.muted, node.label, node.ui = bool(n.get("muted")), n.get("label"), dict(n.get("ui", {}))
                new_ids.append(node.id)
            for lnk in data.get("links", []):
                link = Link.from_dict(lnk)
                if link.from_node in remap and link.to_node in remap:
                    try:
                        self.graph.connect(
                            remap[link.from_node], link.from_socket, remap[link.to_node], link.to_socket
                        )
                    except (GraphError, KeyError):
                        pass
            new_boxes = []
            for f in frames:
                f = Frame.from_dict(f.to_dict())
                f.id = uuid.uuid4().hex[:12]
                x, y, w, h = f.rect
                f.rect = (round(x + shift.x(), 1), round(y + shift.y(), 1), w, h)
                self.graph.frames[f.id] = f
                new_boxes.append(f.id)
            self._rebuild()
            for nid in new_ids:
                self.node_items[nid].setSelected(True)
            for fid in new_boxes:
                self.frame_items[fid].setSelected(True)
            self._place_clear(new_ids, new_boxes)

        self._edit("Paste", do)

    def duplicate_selected(self) -> None:
        items, boxes = self.selected_nodes(), self.selected_boxes()
        if items or boxes:
            self._paste_data(self._copy_data(items, boxes), offset=QPointF(30, 30))

    def copy_selected(self) -> None:
        import json

        from qgis.PyQt.QtCore import QMimeData

        items, boxes = self.selected_nodes(), self.selected_boxes()
        if not items and not boxes:
            return
        text = json.dumps(self._copy_data(items, boxes))
        mime = QMimeData()
        mime.setData(CLIPBOARD_MIME, text.encode())
        mime.setText(text)
        QApplication.clipboard().setMimeData(mime)

    def paste(self, at: QPointF) -> None:
        import json

        mime = QApplication.clipboard().mimeData()
        if mime is None:
            return
        raw = bytes(mime.data(CLIPBOARD_MIME)).decode() if mime.hasFormat(CLIPBOARD_MIME) else mime.text()
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return
        if isinstance(data, dict) and data.get("format") == "qnodes-graph":
            self._paste_data(data, at=at)

    def set_value(self, node_id: str, name: str, value: Any, record: bool = True) -> None:
        """record=False: live update while dragging (begin_edit/end_edit wrap it)."""
        node = self.graph.nodes[node_id]
        if node.values.get(name) == value:
            return
        if record:
            self.begin_edit()
        node.values[name] = value
        self.node_items[node_id].update()
        self.update_formulas()
        if record:
            sdef = self.node_items[node_id].node_type.input(name)
            self.end_edit(f"Change {sdef.display_name}")
        else:
            self.graphEdited.emit(True)

    def set_values(self, node_id: str, values: dict[str, Any], text: str = "Edit parameters") -> None:
        """Several values in one undo step (parameter panel)."""
        node = self.graph.nodes[node_id]
        changed = {k: v for k, v in values.items() if node.values.get(k) != v}
        if not changed:
            return

        def do():
            node.values.update(changed)
            self.node_items[node_id].relayout()
            self.update_formulas()

        self._edit(text, do)

    def rename_node(self, node_id: str, label: str | None) -> None:
        def do():
            self.graph.nodes[node_id].label = label
            self.node_items[node_id].relayout()

        self._edit("Rename node", do, affects=False)

    def toggle_mute(self) -> None:
        items = self.selected_nodes()
        if not items:
            return

        def do():
            mute = not all(i.node.muted for i in items)
            for i in items:
                i.node.muted = mute
                i.update()
            for li in self.link_items.values():
                li.update()

        self._edit("Mute", do)

    def toggle_collapsed(self, items: list[NodeItem] | None = None) -> None:
        items = items or self.selected_nodes()
        if not items:
            return

        def do():
            collapse = not all(i.collapsed for i in items)
            for i in items:
                if collapse:
                    i.node.ui["collapsed"] = True
                else:
                    i.node.ui.pop("collapsed", None)
                i.relayout()
            self._sync_links()

        self._edit("Collapse", do, affects=False)

    def toggle_advanced(self, item: NodeItem) -> None:
        def do():
            if item.show_advanced:
                item.node.ui.pop("show_advanced", None)
            else:
                item.node.ui["show_advanced"] = True
            item.relayout()
            self._sync_links()

        self._edit("Show advanced", do, affects=False)

    # ---- links ------------------------------------------------------------------

    def connect_sockets(self, out_sock: SocketItem, in_sock: SocketItem) -> bool:
        try:
            self.graph.connect(out_sock.node_id, out_sock.name, in_sock.node_id, in_sock.name)
        except GraphError as exc:
            self.show_message(str(exc))
            return False
        if nodegroups.NEW_SOCKET in (out_sock.name, in_sock.name):
            self._rebuild()  # the group got a new socket: Group Input / Output changed
        else:
            self._refresh_linked_inputs({in_sock.node_id})
        return True

    def cut_links(self, path: QPainterPath) -> None:
        hits = [li.link for li in self.link_items.values() if li.link and li.path().intersects(path)]
        if not hits:
            return

        def do():
            for link in hits:
                self.graph.remove_link(link)
            self._refresh_linked_inputs({lnk.to_node for lnk in hits})

        self._edit("Cut links", do)

    def begin_link_drag(self, sock: SocketItem, pos: QPointF) -> None:
        self.begin_edit()
        origin = sock
        if not sock.is_output:
            # Dragging out of a connected input picks the link up (as in Blender).
            # A multi-input gives up its last link.
            links = self.graph.links_into(sock.node_id, sock.name)
            existing = links[-1] if links else None
            if existing is not None:
                src = self.node_items[existing.from_node].socket(True, existing.from_socket)
                self.graph.remove_link(existing)
                self._refresh_linked_inputs({sock.node_id})
                if src is not None:
                    origin = src
        temp = LinkItem(origin if origin.is_output else None, None if origin.is_output else origin)
        temp.free_end = pos
        temp.update_path()
        self.addItem(temp)
        self._drag = {"origin": origin, "temp": temp}
        self._mark_compatible(origin)

    def _compatible(self, origin: SocketItem, other: SocketItem) -> bool:
        if other.is_output == origin.is_output or other.node_item is origin.node_item:
            return False
        out, inp = (origin, other) if origin.is_output else (other, origin)
        if not can_link(out.sdef, inp.sdef):
            return False
        if isinstance(inp.node_item, RerouteItem):  # into a reroute: must fit where it leads
            return all(can_link(out.sdef, d) for d in self._reroute_targets(inp.node_id))
        return True

    def _reroute_targets(self, node_id: str, seen: set | None = None) -> list[SocketDef]:
        """The inputs a reroute point (and the reroutes after it) finally feeds."""
        seen = seen if seen is not None else set()
        seen.add(node_id)
        out = []
        for link in self.graph.outgoing(node_id):
            target = self.graph.nodes.get(link.to_node)
            if target is None or link.to_node in seen:
                continue
            if target.type_id == nodegroups.REROUTE:
                out += self._reroute_targets(link.to_node, seen)
            elif target.type_id in self.registry:
                try:
                    out.append(self.registry.get(target.type_id).input(link.to_socket))
                except KeyError:
                    pass
        return out

    def _mark_compatible(self, origin: SocketItem | None) -> None:
        for item in self.node_items.values():
            for sock in item.sockets.values():
                sock.dimmed = origin is not None and sock is not origin and not self._compatible(origin, sock)
                sock.update()

    def _socket_at(self, pos: QPointF) -> SocketItem | None:
        for it in self.items(pos):
            if isinstance(it, SocketItem) and it.isVisible():
                return it
        # A little forgiveness: snap to the nearest socket within 14 px.
        best, best_d = None, 14.0
        for item in self.node_items.values():
            for sock in item.sockets.values():
                if not sock.isVisible():
                    continue
                d = (sock.scenePos() - pos).manhattanLength()
                if d < best_d:
                    best, best_d = sock, d
        return best

    def update_link_drag(self, pos: QPointF) -> None:
        if self._drag is None:
            return
        temp: LinkItem = self._drag["temp"]
        target = self._socket_at(pos)
        origin = self._drag["origin"]
        if target is not None and self._compatible(origin, target):
            temp.free_end = target.scenePos()
            temp.valid = True
        else:
            temp.free_end = pos
            temp.valid = target is None
        temp.update_path()

    def end_link_drag(self, pos: QPointF, screen_pos=None) -> None:
        if self._drag is None:
            return
        drag, self._drag = self._drag, None
        self.removeItem(drag["temp"])
        self._mark_compatible(None)
        origin: SocketItem = drag["origin"]
        target = self._socket_at(pos)
        if target is not None and self._compatible(origin, target):
            out, inp = (origin, target) if origin.is_output else (target, origin)
            self.connect_sockets(out, inp)
            self.end_edit("Connect")
            return
        if target is None and self.search_opener is not None and screen_pos is not None:
            # Released on empty canvas: search for a node that fits and connect it.
            self.end_edit("Disconnect")  # records a picked-up link, if any
            self.search_opener(screen_pos, pos, origin)
            return
        self.end_edit("Disconnect")

    def add_node_connected(self, type_id: str, pos: QPointF, origin: SocketItem) -> None:
        """Add a node from link-drag search and connect its first fitting socket."""
        node_type = self.registry.get(type_id)
        candidates = node_type.inputs if origin.is_output else node_type.outputs
        pick = next(
            (
                s
                for s in candidates
                if (can_link(origin.sdef, s) if origin.is_output else can_link(s, origin.sdef))
            ),
            None,
        )
        origin_ref = (origin.node_id, origin.is_output, origin.name)
        place = QPointF(pos.x() if origin.is_output else pos.x() - 200, pos.y() - 20)

        def do():
            node = self.graph.add_node(type_id, position=(round(place.x(), 1), round(place.y(), 1)))
            self._create_node_item(node)
            if pick is not None:
                nid, is_out, name = origin_ref
                if is_out:
                    self.graph.connect(nid, name, node.id, pick.name)
                else:
                    self.graph.connect(node.id, pick.name, nid, name)
            self._rebuild()
            self.clearSelection()
            self.node_items[node.id].setSelected(True)
            self._settle([node.id])

        self._edit(f"Add {node_type.label}", do)

    def compatible_filter(self, origin: SocketItem) -> Callable[[Any], bool]:
        def ok(node_type) -> bool:
            sockets = node_type.inputs if origin.is_output else node_type.outputs
            if origin.is_output:
                return any(can_link(origin.sdef, s) for s in sockets)
            return any(can_link(s, origin.sdef) for s in sockets)

        return ok

    # ---- viewer --------------------------------------------------------------------

    def connect_to_viewer(self, item: NodeItem) -> None:
        """Ctrl+Shift+click: show this node's result; repeat to cycle its outputs."""
        if item.node_type is None or item.node.type_id == VIEWER_TYPE_ID:
            return
        outs = [
            s for s in item.node_type.outputs if s.type in (T.VECTOR, T.RASTER, T.POINTCLOUD, T.MESH, T.ANY)
        ]
        if not outs or VIEWER_TYPE_ID not in self.registry:
            return
        idx = self._viewer_cycle.get(item.node.id, -1) + 1
        current = next(
            (
                lnk
                for lnk in self.graph.links
                if self.graph.nodes[lnk.to_node].type_id == VIEWER_TYPE_ID and lnk.from_node == item.node.id
            ),
            None,
        )
        if current is None:
            idx = 0
        out = outs[idx % len(outs)]
        self._viewer_cycle[item.node.id] = idx % len(outs)

        def do():
            # No full rebuild here: we are inside the clicked node's mouse handler.
            viewer = next((n for n in self.graph.nodes.values() if n.type_id == VIEWER_TYPE_ID), None)
            if viewer is None:
                p = item.pos()
                viewer = self.graph.add_node(VIEWER_TYPE_ID, position=(p.x() + item.width + 80, p.y()))
                self._create_node_item(viewer)
            self.graph.connect(item.node.id, out.name, viewer.id, "layer")
            self._refresh_linked_inputs({viewer.id})

        self._edit("Connect to viewer", do)

    # ---- pickers ----------------------------------------------------------------------

    def layer_display_name(self, ref: Any) -> str:
        if not isinstance(ref, str):
            return getattr(ref, "name", lambda: str(ref))()
        try:
            return self.layers.name(ref)
        except Exception:
            return ref

    def pick_layer(self, item: NodeItem, sdef: SocketDef, screen_pos) -> None:
        layer_type = sdef.meta.get("layer_type", "vector")
        menu = QMenu()
        layers = self.layers.layers(layer_type)
        for lid, name in layers:
            act = menu.addAction(name)
            act.setData(lid)
        if not layers:
            act = menu.addAction(f"No {layer_type} layers in the project")
            act.setEnabled(False)
        menu.addSeparator()
        browse = menu.addAction("Browse for a file…")
        chosen = menu.exec(screen_pos)
        if chosen is None:
            return
        if chosen is browse:
            path, _ = QFileDialog.getOpenFileName(None, f"Open {layer_type} file")
            if path:
                self.set_value(item.node.id, sdef.name, path)
        elif chosen.data():
            self.set_value(item.node.id, sdef.name, chosen.data())

    def pick_choice(self, item: NodeItem, sdef: SocketDef, screen_pos) -> None:
        choices = sdef.meta.get("choices", [])
        current = item.node.values.get(sdef.name, sdef.default)
        menu = QMenu()
        for i, c in enumerate(choices):
            act = menu.addAction(str(c))
            act.setCheckable(True)
            act.setChecked(current == i or current == c)
            act.setData(i)
        chosen = menu.exec(screen_pos)
        if chosen is not None:
            # Processing enums use indexes (or the option text, "static strings");
            # manifest choices use the string itself.
            value = chosen.data() if sdef.type == T.INTEGER else choices[chosen.data()]
            self.set_value(item.node.id, sdef.name, value)

    def browse_file(self, item: NodeItem, sdef: SocketDef) -> None:
        if sdef.meta.get("widget") == "folder":
            path = QFileDialog.getExistingDirectory(None, sdef.display_name)
        elif sdef.meta.get("format_input"):
            self.choose_export_file(item, sdef)
            return
        elif sdef.meta.get("widget") == "save_file" or sdef.meta.get("processing_type", "").endswith(
            "Destination"
        ):
            path, _ = QFileDialog.getSaveFileName(None, sdef.display_name)
        else:
            path, _ = QFileDialog.getOpenFileName(None, sdef.display_name, "", sdef.meta.get("filter", ""))
        if path:
            self.set_value(item.node.id, sdef.name, path)

    def choose_export_file(self, item: NodeItem, sdef: SocketDef) -> None:
        """Save dialog listing the export formats; sets the path and the Format in one step."""
        from qgis.core import QgsRasterLayer

        from ..qgis_nodes import io_nodes

        format_name = sdef.meta["format_input"]
        node = item.node
        current = io_nodes.export_format(node.values.get(format_name))
        upstream = self.upstream_layers(node.id, "layer")
        kind = "raster" if upstream and isinstance(upstream[0], QgsRasterLayer) else "vector"
        if current is not None:
            kind = current.kind
        formats = [f for f in io_nodes.EXPORT_FORMATS if f.kind == kind]
        formats += [f for f in io_nodes.EXPORT_FORMATS if f.kind != kind]
        filters = [f.file_filter for f in formats]
        chosen_filter = (current or formats[0]).file_filter
        start = str(node.values.get(sdef.name) or "")
        path, picked = QFileDialog.getSaveFileName(
            self.dialog_parent(), "Export to", start, ";;".join(filters), chosen_filter
        )
        if not path:
            return
        fmt = next((f for f in formats if f.file_filter == picked), None)
        values: dict[str, Any] = {sdef.name: path}
        if fmt is not None:
            if not path.lower().endswith(fmt.extension):
                values[sdef.name] = path + fmt.extension
            values[format_name] = fmt.choice
        self.set_values(node.id, values, "Choose export file")

    # ---- upstream layers (field / band / expression pickers, parameter panel) ---------

    def iface(self):
        if self.qgis_iface is not None:
            return self.qgis_iface
        try:
            from qgis.utils import iface
        except ImportError:  # pragma: no cover
            return None
        return iface

    def dialog_parent(self):
        views = self.views()
        return views[0].window() if views else None

    def keep_map_tool(self, tool) -> None:
        self._map_tool = tool  # keeps a canvas tool alive while it is in use

    def capture_outputs(self, results: dict[str, NodeResult]) -> None:
        """Main thread, after a run: remember what each layer output looks like."""
        from ..qgis_nodes import schemas

        for nid, r in results.items():
            if not r.has_outputs:
                continue
            for name, value in r.outputs.items():
                s = schemas.capture(value)
                if s is not None:
                    self.schemas[(nid, name)] = s
        flat = nodegroups.flatten(self.root).graph
        for key in [k for k in self.schemas if k[0] not in flat.nodes]:
            del self.schemas[key]
        self.update_field_layers()  # layers made by the run are known now

    def _field_uses(self, node_id: str) -> list[tuple[str, list[str]]]:
        """Every node a field node's expression ends up in (through other field nodes and
        reroutes), with its layer inputs the expression is evaluated on: [(node id, input names)]."""
        seen, todo, out = set(), [node_id], []
        while todo:
            nid = todo.pop(0)
            if nid in seen:
                continue
            seen.add(nid)
            for link in self.graph.outgoing(nid):
                target = self.graph.nodes.get(link.to_node)
                if target is None or target.type_id not in self.registry:
                    continue
                if target.type_id in fields.FIELD_TYPES or target.type_id == nodegroups.REROUTE:
                    todo.append(link.to_node)
                    continue
                ttype = self.registry.get(target.type_id)
                try:
                    parent = ttype.input(link.to_socket).meta.get("parent")
                except KeyError:
                    continue
                names = [parent] if parent else [i.name for i in ttype.inputs if i.type in LAYER_SOCKET_TYPES]
                if (link.to_node, names) not in out:
                    out.append((link.to_node, names))
        return out

    def _use_layers(self, node_id: str, names: list[str], flat=None) -> list:
        for name in names:
            layers = self.upstream_layers(node_id, name, flat)
            if layers:
                return layers
        return []

    def downstream_layers(self, node_id: str) -> tuple[list, str | None]:
        """Field nodes have no layer of their own: the layers of the node their expression is used
        in (through other field nodes and reroutes). Also the node to preview when that layer is not
        known yet (None: no such node)."""
        pending = None
        for target, names in self._field_uses(node_id):
            layers = self._use_layers(target, names)
            if layers:
                return layers, None
            for name in names:
                links = self.graph.links_into(target, name)
                if links and pending is None:
                    pending = links[0].from_node
        return [], pending

    def _fields_named(self, node) -> list[str]:
        """The field names a field node itself refers to (Attribute: its name; Expression: the
        columns of its text)."""
        if self.graph.links_into(node.id, "name") or self.graph.links_into(node.id, "expression"):
            return []
        if node.type_id == "qnodes.field_attribute":
            name = str(node.values.get("name") or "")
            return [name] if name else []
        if node.type_id == "qnodes.field_expression":
            from qgis.core import QgsExpression

            text = fields._SLOT.sub("NULL", str(node.values.get("expression") or ""))
            expr = QgsExpression(text)
            if expr.hasParserError():
                return []
            return sorted(c for c in expr.referencedColumns() if c and not c.startswith("#!"))
        return []

    def update_field_layers(self) -> None:
        """Field nodes show the layers their expression is used on, and warn about fields those
        layers lack."""
        items = [i for i in self.node_items.values() if i.node.type_id in fields.FIELD_TYPES]
        if not items:
            return
        flat = nodegroups.flatten(self.root)
        found: dict = {}
        for item in items:
            layers, unknown = [], 0
            for target, names in self._field_uses(item.node.id):
                key = (target, tuple(names))
                if key not in found:
                    found[key] = self._use_layers(target, names, flat)[:1]
                if found[key]:
                    layers += found[key]
                else:
                    unknown += 1
            info = []
            for layer in layers:
                have = layer.fields().names() if hasattr(layer, "fields") else None
                if (layer.name(), have) not in info:
                    info.append((layer.name(), have))
            use = fields.FieldUse(
                layers=tuple(dict.fromkeys(n for n, _ in info)),
                unknown=unknown,
                missing=fields.find_missing(self._fields_named(item.node), info),
            )
            if use != item.field_use:
                first = item.field_use is None
                item.field_use = use
                item.relayout() if first else item.update()

    def upstream_layers(self, node_id: str, input_name: str, flat=None) -> list:
        """Layers connected to an input, for pickers: the project layer of a layer
        input node, or a preview of what the upstream node produced in the last run."""
        from ..qgis_nodes import schemas

        out = []
        flat = flat or nodegroups.flatten(self.root)
        for link in self.graph.links_into(node_id, input_name):
            # through groups: the node that really makes it
            src_id, src_socket = flat.source(self.flat_id(link.from_node), link.from_socket)
            src = flat.graph.nodes.get(src_id)
            if src is None:
                continue
            layer_type = next((k for k, v in LAYER_INPUTS.items() if v == src.type_id), None)
            if layer_type is not None:
                layer = schemas.from_layer_ref(src.values.get("layer"), layer_type)
                if layer is not None:
                    out.append(layer)
                continue
            s = self.schemas.get((src_id, src_socket))
            for one in s if isinstance(s, list) else [s]:
                layer = one.make() if one is not None else None
                if layer is not None:
                    out.append(layer)
        return out

    # ---- node groups ----------------------------------------------------------------

    def group_selected(self) -> NodeItem | None:
        """Ctrl+G: pack the selected nodes into a new group node."""
        ids = [i.node.id for i in self.selected_nodes() if i.node.type_id not in nodegroups.IO_TYPES]
        if not ids:
            self.show_message("Select the nodes to group first.")
            return None

        def do():
            node = nodegroups.make_group(self.graph, ids)
            self._rebuild()
            self.clearSelection()
            self.node_items[node.id].setSelected(True)
            return self.node_items[node.id]

        return self._edit("Group", do)

    def ungroup_selected(self) -> None:
        """Ctrl+Alt+G: put the inner nodes of the selected group nodes back in their place."""
        ids = [i.node.id for i in self.selected_nodes() if self.is_group_node(i.node.id)]
        if not ids:
            self.show_message("Select a group node to ungroup.")
            return

        def do():
            new = []
            for nid in ids:
                new += nodegroups.ungroup(self.graph, nid)
            self._rebuild()
            self.clearSelection()
            for nid in new:
                if nid in self.node_items:
                    self.node_items[nid].setSelected(True)

        self._edit("Ungroup", do)

    def is_group_node(self, node_id: str) -> bool:
        node = self.graph.nodes.get(node_id)
        return node is not None and nodegroups.group_id_of(node.type_id) in self.graph.groups

    def group_size(self, node_id: str) -> int:
        """Nodes inside a group node (not counting Group Input / Output)."""
        node = self.graph.nodes.get(node_id)
        group = self.graph.groups.get(nodegroups.group_id_of(node.type_id) or "") if node else None
        if group is None:
            return 0
        return sum(1 for n in group.graph.nodes.values() if n.type_id not in nodegroups.IO_TYPES)

    def enter_group(self, item: NodeItem) -> None:
        """Show the inside of a group node (double-click or Tab)."""
        if self.is_group_node(item.node.id):
            self.set_path([*self.path, item.node.id])

    def exit_group(self, levels: int = 1) -> bool:
        """Back out of `levels` groups (U); False when already at the top."""
        if not self.path:
            return False
        left = self.path[-1]
        self.set_path(self.path[: max(0, len(self.path) - levels)])
        if levels == 1 and left in self.node_items:
            self.clearSelection()
            self.node_items[left].setSelected(True)
        return True

    def rename_group(self, item: NodeItem, name: str) -> None:
        """The group's name: shown on every node of this group."""
        gid = nodegroups.group_id_of(item.node.type_id)
        group = self.graph.groups.get(gid) if gid else None
        name = name.strip()
        if group is None or not name or name == group.name:
            return

        def do():
            group.name = name
            item.node.label = None  # the group's name is the title
            self._rebuild()

        self._edit("Rename group", do, affects=False)

    def rename_group_socket(self, item: NodeItem, sdef: SocketDef, label: str) -> None:
        """Inside a group: the name a group input/output shows (on Group Input / Output and
        on every group node of this group)."""
        group = self.graph.owner
        if group is None or item.node.type_id not in nodegroups.IO_TYPES:
            return
        kind = "inputs" if item.node.type_id == nodegroups.GROUP_INPUT else "outputs"
        if not any(s.name == sdef.name for s in group.sockets(kind)):
            return

        def do():
            if nodegroups.rename_socket(group, kind, sdef.name, label):
                self._rebuild()

        self._edit("Rename group socket", do, affects=False)

    def unused_groups(self) -> list[str]:
        return nodegroups.unused_groups(self.root)

    def remove_unused_groups(self) -> None:
        """Forget groups no node uses any more (they are offered in the search until then)."""

        def do():
            return nodegroups.remove_unused_groups(self.root)

        gone = self._edit("Remove unused groups", do, affects=False) or []
        self.show_message(f"Removed {len(gone)} unused group(s)." if gone else "No unused groups.")

    def save_group_to_library(self, item: NodeItem, folder: str, overwrite: bool = False) -> str:
        """Write a group node's group to a library folder; returns the file.
        Raises FileExistsError when another group's file has that name."""
        from ..core import grouplib

        gid = nodegroups.group_id_of(item.node.type_id)
        if gid is None or gid not in self.graph.groups:
            raise ValueError("not a group node")
        path = grouplib.current().save(self.root, gid, folder, overwrite)
        self.show_message(f"Saved “{self.graph.groups[gid].name}” to {path}")
        return path

    def remove_unused_group_sockets(self) -> None:
        """Inside a group: drop the group's sockets that nothing inside is linked to."""
        if self.graph.owner is None:
            return
        graph = self.graph

        def do():
            gone = nodegroups.remove_unused_sockets(graph)
            self._rebuild()
            return gone

        gone = self._edit("Remove unused group sockets", do)
        self.show_message(
            f"Removed {len(gone)} unused group socket(s)." if gone else "No unused group sockets."
        )

    def edit_style(self, item: NodeItem, kind: str) -> None:
        """Style / Labels node: QGIS's style or labels dialog."""
        from . import style_editor

        try:
            style_editor.edit(self, item, kind)
        except Exception as exc:  # never let a dialog problem break the editor
            self.show_message(f"Could not open the {kind} editor: {exc}")

    def edit_export(self, item: NodeItem) -> None:
        """Export node: QGIS's "Save Vector/Raster Layer as…" dialog for the incoming data."""
        from . import export_editor

        try:
            export_editor.edit(self, item)
        except Exception as exc:  # never let a dialog problem break the editor
            self.show_message(f"Could not open the export settings: {exc}")

    def dialog_values(self, item: NodeItem) -> list[SocketDef]:
        """The node's fields set in a QGIS dialog (style, labels, export settings) that hold a value."""
        if item.node_type is None:
            return []
        return [
            s
            for s in item.node_type.inputs
            if s.meta.get("widget") in ("style", "labels", "export") and item.node.values.get(s.name)
        ]

    def clear_value(self, item: NodeItem, sdef: SocketDef) -> None:
        self.set_values(item.node.id, {sdef.name: None}, f"Clear {sdef.label.rstrip('…')}")

    def open_parameters(self, item: NodeItem, focus: str | None = None) -> None:
        """The node's full parameter panel (QGIS Processing widgets)."""
        if item.node_type is None:
            return
        editor = next(
            (
                s.meta["widget"]
                for s in item.node_type.inputs
                if s.meta.get("widget") in ("style", "labels", "export")
            ),
            None,
        )
        if editor == "export":
            self.edit_export(item)
            return
        if editor is not None:
            self.edit_style(item, editor)
            return
        if self.is_group_node(item.node.id):
            self.enter_group(item)
            return
        if item.node.type_id in nodegroups.IO_TYPES:
            self.show_message("Link to the empty socket to add a group input or output.")
            return
        from qgis.core import QgsApplication

        if QgsApplication.processingRegistry().algorithmById(item.node.type_id) is None:
            self.show_message("This node has no parameter panel: edit its fields directly.")
            return
        from .params_dialog import ParametersDialog

        dlg = ParametersDialog(self, item, focus, self.dialog_parent())
        try:
            dlg.exec()
        finally:
            from qgis.PyQt import sip

            sip.delete(dlg)  # now, not later: frees its preview layers (and QGIS 4 widgets, see the dialog)

    def edit_field(self, item: NodeItem, sdef: SocketDef, screen_pos, alt: bool = False) -> bool:
        """Open the special editor for a field, if it has one. Returns False for plain fields."""
        from . import pickers

        widget = sdef.meta.get("widget")
        value = item.node.values.get(sdef.name, sdef.default)
        if alt and sdef.meta.get("dynamic"):
            pickers.edit_data_defined(self, item, sdef)
        elif widget in ("style", "labels"):
            self.edit_style(item, widget)
        elif widget == "export":
            self.edit_export(item)
        elif widget == "processing" or isinstance(value, dict):
            self.open_parameters(item, focus=sdef.name)
        elif widget == "field":
            pickers.pick_field(self, item, sdef, screen_pos)
        elif widget == "field_name":
            pickers.pick_field_name(self, item, sdef, screen_pos)
        elif widget == "band":
            pickers.pick_band(self, item, sdef, screen_pos)
        elif widget == "expression":
            pickers.edit_expression(self, item, sdef)
        elif widget == "crs":
            pickers.pick_crs(self, item, sdef)
        elif widget == "extent":
            pickers.pick_extent(self, item, sdef, screen_pos)
        elif widget == "point":
            pickers.pick_point(self, item, sdef, screen_pos)
        elif widget == "color":
            pickers.pick_color(self, item, sdef)
        elif sdef.meta.get("choices") and sdef.meta.get("multiple"):
            pickers.pick_choices(self, item, sdef)
        else:
            return False
        return True

    # ---- run feedback ------------------------------------------------------------------

    def request_run_node(self, node_id: str) -> None:
        """Preview what `node_id` (a shown node) needs; a group node runs its whole inside."""
        self.runNodeRequested.emit(self.flat_ids(node_id))

    def flat_ids(self, node_id: str) -> list[str]:
        """The ids a shown node has in the flattened graph (all inner nodes for a group node)."""
        node = self.graph.nodes.get(node_id)
        if node is not None and nodegroups.group_id_of(node.type_id) in self.graph.groups:
            flat = nodegroups.flatten(self.root).graph
            start = self.flat_id(node_id) + "/"
            return sorted(n for n in flat.nodes if n.startswith(start))
        return [self.flat_id(node_id)]

    def item_for(self, flat_id: str) -> NodeItem | None:
        """The shown node a flattened id belongs to: the node itself, or the group node holding it."""
        prefix = self.prefix
        if not flat_id.startswith(prefix):
            return None
        return self.node_items.get(flat_id[len(prefix) :].split("/", 1)[0])

    def result_for(self, node_id: str) -> NodeResult | None:
        """A shown node's result; for a group node, what its inner nodes add up to."""
        key = self.flat_id(node_id)
        if key in self.results:
            return self.results[key]
        inner = [r for k, r in self.results.items() if k.startswith(key + "/")]
        if not inner:
            return None
        return nodegroups.combined_result(inner)

    def result_arrived(self, flat_id: str, result: NodeResult) -> None:
        self.results[flat_id] = result
        item = self.item_for(flat_id)
        if item is not None:
            self._show_result(item, self.result_for(item.node.id))

    @staticmethod
    def _show_result(item: NodeItem, r: NodeResult | None) -> None:
        if r is None:
            item.set_status(None)
            return
        item.set_status(
            r.status.value,
            r.error,
            r.seconds if r.status in (Status.OK, Status.CACHED) else None,
            r.sampling_label if r.has_outputs else "",
        )

    def show_message(self, text: str) -> None:
        self.message.emit(text)

    def mark_running(self, node_ids: list[str]) -> None:
        """Show `node_ids` (flattened ids) as running (the dock passes only nodes that will really run)."""
        for flat_id in node_ids:
            item = self.item_for(flat_id)
            if item is not None:
                item.set_status("running")

    def apply_results(self, results: dict[str, NodeResult], clear_others: bool = False) -> None:
        """Show run results (by flattened id). `clear_others`: the run covered the whole
        graph, so nodes it left out (not connected to an output) lose their old status."""
        if results is not self.results:
            self.results = dict(results) if clear_others else {**self.results, **results}
        for nid, item in self.node_items.items():
            r = self.result_for(nid)
            if r is None:
                if clear_others or item.status == "running":
                    item.set_status(None)
                continue
            self._show_result(item, r)

    def clear_status(self) -> None:
        self.results = {}
        for item in self.node_items.values():
            item.set_status(None)

    def nodes_bounding_rect(self, only_selected: bool = False) -> QRectF:
        items = self.selected_nodes() if only_selected else list(self.node_items.values())
        boxes = self.selected_boxes() if only_selected else list(self.frame_items.values())
        rect = QRectF()
        for it in items:
            rect = rect.united(it.sceneBoundingRect())
        for box in boxes:
            rect = rect.united(box.area())
        return rect
