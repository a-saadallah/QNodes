"""GraphScene: the editor's controller.

Owns the Graph model, creates and updates the items, and records every edit
for undo/redo. Undo uses whole-graph snapshots: simple and reliable, and a
graph is small (a few KB of JSON).
"""

from __future__ import annotations

import copy
import uuid
from typing import Any, Callable

from qgis.PyQt.QtCore import QPointF, QRectF, Qt, pyqtSignal
from qgis.PyQt.QtGui import QPainterPath
from qgis.PyQt.QtWidgets import QApplication, QFileDialog, QGraphicsScene, QMenu

from ..core.engine import NodeResult, Status
from ..core.graph import Graph, GraphError, Link
from ..core.registry import NodeRegistry
from ..core.sockets import SocketDef, SocketType, can_link
from .items import LinkItem, NodeItem, SocketItem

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


class GraphScene(QGraphicsScene):
    # True when the change can alter results (re-run), False for layout only.
    graphEdited = pyqtSignal(bool)  # noqa: N815
    runNodeRequested = pyqtSignal(str)  # noqa: N815
    message = pyqtSignal(str)

    def __init__(self, registry: NodeRegistry, layer_provider: LayerProvider | None = None, parent=None):
        super().__init__(parent)
        self.registry = registry
        self.layers = layer_provider or LayerProvider()
        self.graph = Graph(registry)
        self.node_items: dict[str, NodeItem] = {}
        self.link_items: dict[Link, LinkItem] = {}
        self.undo_stack = QUndoStack(self)
        self._pending: dict | None = None  # snapshot taken by begin_edit()
        self._drag: dict[str, Any] | None = None  # link drag state
        self._moved = False
        # A node dragged onto a link: (node id, link, input name, output name), shown highlighted.
        self._insert: tuple[str, Link, str, str] | None = None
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

    def set_graph(self, graph: Graph) -> None:
        self.graph = graph
        self.schemas.clear()  # they describe the previous graph's results
        self.undo_stack.clear()
        self._rebuild()

    def snapshot(self) -> dict:
        return copy.deepcopy(self.graph.to_dict())

    def restore(self, data: dict, affects: bool = True) -> None:
        selected = {i.node.id for i in self.selected_nodes()}
        self.graph = Graph.from_dict(copy.deepcopy(data), self.registry)
        self._rebuild()
        for nid in selected:
            if nid in self.node_items:
                self.node_items[nid].setSelected(True)
        self.graphEdited.emit(affects)

    def _rebuild(self) -> None:
        self._drag = None
        self._insert = None
        self.clear()
        self.node_items.clear()
        self.link_items.clear()
        for node in self.graph.nodes.values():
            self._create_node_item(node)
        for link in self.graph.links:
            self._create_link_item(link)
        self._refresh_linked_inputs()

    def _create_node_item(self, node) -> NodeItem:
        node_type = self.registry.get(node.type_id) if node.type_id in self.registry else None
        item = NodeItem(node, node_type)
        self.addItem(item)
        self.node_items[node.id] = item
        item.relayout()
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
            linked = {l.to_socket for l in self.graph.incoming(nid)}
            if linked != item.linked_inputs or node_ids is None:
                item.linked_inputs = linked
                item.relayout()
        self._sync_links()

    def _sync_links(self) -> None:
        """Recreate link items so they attach to the (re-created) sockets."""
        for li in list(self.link_items.values()):
            self.removeItem(li)
        self.link_items.clear()
        for link in self.graph.links:
            self._create_link_item(link)

    def node_moved(self, item: NodeItem) -> None:
        self._moved = True
        nid = item.node.id
        for link, li in self.link_items.items():
            if nid in (link.from_node, link.to_node):
                li.update_path()
        self._find_insert(item)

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
        inserted = False
        if insert is not None:
            try:
                inserted = self._apply_insert(insert)
            except Exception:
                self.restore(before)
                raise
        if changed or inserted:
            text = "Insert node" if inserted else "Move nodes"
            self.undo_stack.push(SnapshotCommand(self, before, self.snapshot(), text, inserted))
            self.graphEdited.emit(inserted)

    # =========================================================================
    # editing operations
    # =========================================================================

    def selected_nodes(self) -> list[NodeItem]:
        return [i for i in self.selectedItems() if isinstance(i, NodeItem)]

    def add_node(self, type_id: str, pos: QPointF, values: dict | None = None) -> NodeItem:
        def do():
            node = self.graph.add_node(type_id, position=(round(pos.x(), 1), round(pos.y(), 1)))
            if values:
                node.values.update(values)
            item = self._create_node_item(node)
            self.clearSelection()
            item.setSelected(True)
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
        if not nodes and not links:
            return

        def do():
            for link in links:
                self.graph.disconnect(link.to_node, link.to_socket)
            for item in nodes:
                self.graph.remove_node(item.node.id)
            self._rebuild()

        self._edit("Delete", do)

    def _copy_data(self, items: list[NodeItem]) -> dict:
        ids = {i.node.id for i in items}
        data = self.graph.to_dict()
        data["nodes"] = [n for n in data["nodes"] if n["id"] in ids]
        data["links"] = [
            l for l in data["links"] if l["from"].split(".")[0] in ids and l["to"].split(".")[0] in ids
        ]
        return copy.deepcopy(data)

    def _paste_data(self, data: dict, offset: QPointF | None = None, at: QPointF | None = None) -> None:
        if not data.get("nodes"):
            return

        def do():
            remap = {n["id"]: uuid.uuid4().hex[:12] for n in data["nodes"]}
            xs = [n["position"][0] for n in data["nodes"]]
            ys = [n["position"][1] for n in data["nodes"]]
            shift = offset or QPointF(0, 0)
            if at is not None:
                shift = QPointF(at.x() - min(xs), at.y() - min(ys))
            self.clearSelection()
            new_ids = []
            for n in data["nodes"]:
                n = copy.deepcopy(n)
                n["id"] = remap[n["id"]]
                n["position"] = [n["position"][0] + shift.x(), n["position"][1] + shift.y()]
                if n["type"] not in self.registry:
                    continue
                node = self.graph.add_node(
                    n["type"], id=n["id"], position=tuple(n["position"]), values=n.get("values", {})
                )
                node.muted, node.label, node.ui = bool(n.get("muted")), n.get("label"), dict(n.get("ui", {}))
                new_ids.append(node.id)
            for l in data.get("links", []):
                link = Link.from_dict(l)
                if link.from_node in remap and link.to_node in remap:
                    try:
                        self.graph.connect(
                            remap[link.from_node], link.from_socket, remap[link.to_node], link.to_socket
                        )
                    except (GraphError, KeyError):
                        pass
            self._rebuild()
            for nid in new_ids:
                self.node_items[nid].setSelected(True)

        self._edit("Paste", do)

    def duplicate_selected(self) -> None:
        items = self.selected_nodes()
        if items:
            self._paste_data(self._copy_data(items), offset=QPointF(30, 30))

    def copy_selected(self) -> None:
        import json

        from qgis.PyQt.QtCore import QMimeData

        items = self.selected_nodes()
        if not items:
            return
        text = json.dumps(self._copy_data(items))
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
        self._refresh_linked_inputs({in_sock.node_id})
        return True

    def cut_links(self, path: QPainterPath) -> None:
        hits = [li.link for li in self.link_items.values() if li.link and li.path().intersects(path)]
        if not hits:
            return

        def do():
            for link in hits:
                self.graph.remove_link(link)
            self._refresh_linked_inputs({l.to_node for l in hits})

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
        return can_link(out.sdef, inp.sdef)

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
                l
                for l in self.graph.links
                if self.graph.nodes[l.to_node].type_id == VIEWER_TYPE_ID and l.from_node == item.node.id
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
        for key in [k for k in self.schemas if k[0] not in self.graph.nodes]:
            del self.schemas[key]

    def upstream_layers(self, node_id: str, input_name: str) -> list:
        """Layers connected to an input, for pickers: the project layer of a layer
        input node, or a preview of what the upstream node produced in the last run."""
        from ..qgis_nodes import schemas

        out = []
        for link in self.graph.links_into(node_id, input_name):
            src = self.graph.nodes.get(link.from_node)
            if src is None:
                continue
            layer_type = next((k for k, v in LAYER_INPUTS.items() if v == src.type_id), None)
            if layer_type is not None:
                layer = schemas.from_layer_ref(src.values.get("layer"), layer_type)
                if layer is not None:
                    out.append(layer)
                continue
            s = self.schemas.get((link.from_node, link.from_socket))
            for one in s if isinstance(s, list) else [s]:
                layer = one.make() if one is not None else None
                if layer is not None:
                    out.append(layer)
        return out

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
        from qgis.core import QgsApplication

        if QgsApplication.processingRegistry().algorithmById(item.node.type_id) is None:
            self.show_message("This node has no parameter panel: edit its fields directly.")
            return
        from .params_dialog import ParametersDialog

        dlg = ParametersDialog(self, item, focus, self.dialog_parent())
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()  # frees its preview layers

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
        self.runNodeRequested.emit(node_id)

    def show_message(self, text: str) -> None:
        self.message.emit(text)

    def mark_running(self, node_ids: list[str]) -> None:
        """Show `node_ids` as running (the dock passes only nodes that will really run)."""
        wanted = set(node_ids)
        for nid, item in self.node_items.items():
            if nid in wanted:
                item.set_status("running")

    def apply_results(self, results: dict[str, NodeResult], clear_others: bool = False) -> None:
        """Show run results. `clear_others`: the run covered the whole graph, so
        nodes it left out (not connected to an output) lose their old status."""
        for nid, item in self.node_items.items():
            r = results.get(nid)
            if r is None:
                if clear_others or item.status == "running":
                    item.set_status(None)
                continue
            item.set_status(
                r.status.value,
                r.error,
                r.seconds if r.status in (Status.OK, Status.CACHED) else None,
                r.sampling_label if r.has_outputs else "",
            )

    def clear_status(self) -> None:
        for item in self.node_items.values():
            item.set_status(None)

    def nodes_bounding_rect(self, only_selected: bool = False) -> QRectF:
        items = self.selected_nodes() if only_selected else list(self.node_items.values())
        rect = QRectF()
        for it in items:
            rect = rect.united(it.sceneBoundingRect())
        return rect
