"""The node graph: nodes, links, validation and (de)serialisation.

Saved as JSON (`.qgn` files, or inside the QGIS project).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from .registry import NodeRegistry, RunPolicy
from .sockets import can_link

FORMAT_NAME = "qnodes-graph"
FORMAT_VERSION = 1


class GraphError(ValueError):
    """A graph that cannot be built or read (a ValueError: callers treat it as bad input)."""


@dataclass
class Node:
    type_id: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    values: dict[str, Any] = field(default_factory=dict)  # unconnected input values
    position: tuple[float, float] = (0.0, 0.0)
    policy: RunPolicy | None = None  # None = node type default
    label: str | None = None
    muted: bool = False  # bypass: pass first matching input straight through
    ui: dict[str, Any] = field(default_factory=dict)  # editor state: collapsed, show_advanced

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "type": self.type_id,
            "values": self.values,
            "position": list(self.position),
        }
        if self.policy is not None:
            d["policy"] = self.policy.value
        if self.label:
            d["label"] = self.label
        if self.muted:
            d["muted"] = True
        if self.ui:
            d["ui"] = self.ui
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Node:
        return cls(
            type_id=d["type"],
            id=d["id"],
            values=dict(d.get("values", {})),
            position=_position(d.get("position")),
            policy=RunPolicy(d["policy"]) if d.get("policy") else None,
            label=d.get("label"),
            muted=bool(d.get("muted", False)),
            ui=dict(d.get("ui", {})),
        )


def _position(value: Any) -> tuple[float, float]:
    """A node's place on the canvas; (0, 0) when the file has none or a broken one."""
    try:
        x, y = (float(v) for v in value)
    except (TypeError, ValueError):
        return (0.0, 0.0)
    return (x, y)


FRAME, COMMENT = "frame", "comment"


@dataclass
class Frame:
    """Editor only, never run: a box around nodes (kind "frame": title and colour; moving it
    moves what is inside) or a note on the canvas (kind "comment": text)."""

    kind: str = FRAME
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    rect: tuple[float, float, float, float] = (0.0, 0.0, 320.0, 200.0)  # x, y, width, height
    title: str = ""
    text: str = ""
    color: str = ""  # a name from ui/frames.py COLORS; "" the kind's default

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "kind": self.kind, "rect": [round(v, 1) for v in self.rect]}
        if self.title:
            d["title"] = self.title
        if self.text:
            d["text"] = self.text
        if self.color:
            d["color"] = self.color
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Frame:
        rect = [float(v) for v in d.get("rect", (0, 0, 320, 200))][:4]
        return cls(
            kind=COMMENT if d.get("kind") == COMMENT else FRAME,
            id=str(d.get("id") or uuid.uuid4().hex[:12]),
            rect=tuple(rect + [0.0] * (4 - len(rect))),  # type: ignore[arg-type]
            title=str(d.get("title", "")),
            text=str(d.get("text", "")),
            color=str(d.get("color", "")),
        )


@dataclass(frozen=True)
class Link:
    from_node: str
    from_socket: str
    to_node: str
    to_socket: str

    def to_dict(self) -> dict[str, str]:
        return {
            "from": f"{self.from_node}.{self.from_socket}",
            "to": f"{self.to_node}.{self.to_socket}",
        }

    @classmethod
    def from_dict(cls, d: dict[str, str]) -> Link:
        fn, fs = d["from"].split(".", 1)
        tn, ts = d["to"].split(".", 1)
        return cls(fn, fs, tn, ts)


class Graph:
    def __init__(self, registry: NodeRegistry, groups: dict | None = None, owner=None, root=None) -> None:
        """`groups`: the node groups of the graph file (shared by its inner graphs);
        `owner`: the group whose inside this graph is (None: the top graph)."""
        from .nodegroups import GroupRegistry, base_registry

        self.groups: dict = groups if groups is not None else {}
        self.owner = owner
        self._root = root
        self.registry = GroupRegistry(base_registry(registry), self.groups, owner)
        self.nodes: dict[str, Node] = {}
        self.links: list[Link] = []
        self.frames: dict[str, Frame] = {}  # frames and comments (editor only)
        self.meta: dict[str, Any] = {}

    @property
    def root(self) -> Graph:
        """The top graph of the file (itself, unless this is the inside of a group)."""
        return self._root or self

    # ---- editing -----------------------------------------------------------

    def add_node(self, type_id: str, **kwargs: Any) -> Node:
        from . import grouplib

        lib_id = grouplib.library_id(type_id)
        if lib_id is not None:  # from the group library: copy the group into this file first
            entry = grouplib.current().get(lib_id)
            if entry is None:
                raise GraphError(f"'{type_id}' is no longer in the group library")
            type_id = "group:" + grouplib.add_to_graph(self.root, entry)
        node_type = self.registry.get(type_id)
        node = Node(type_id=type_id, **kwargs)
        if node.id in self.nodes:
            raise GraphError(f"duplicate node id '{node.id}'")
        # Fill defaults for inputs that have none set yet.
        for s in node_type.inputs:
            if s.name not in node.values and s.default is not None:
                node.values[s.name] = s.default
        self.nodes[node.id] = node
        return node

    def remove_node(self, node_id: str) -> None:
        self.nodes.pop(node_id, None)
        self.links = [lnk for lnk in self.links if node_id not in (lnk.from_node, lnk.to_node)]

    def connect(self, from_node: str, from_socket: str, to_node: str, to_socket: str) -> Link:
        from .nodegroups import GROUP_INPUT, GROUP_OUTPUT, NEW_SOCKET

        src = self._node(from_node)
        dst = self._node(to_node)
        src_def = self.registry.get(src.type_id).output(from_socket)
        dst_def = self.registry.get(dst.type_id).input(to_socket)
        if NEW_SOCKET in (from_socket, to_socket) and self.owner is not None:
            # The empty "+" socket of Group Input / Output: add a socket to the group.
            if from_socket == to_socket:
                raise GraphError("connect the new group socket to a node")
            if from_socket == NEW_SOCKET and src.type_id == GROUP_INPUT:
                src_def = self.owner.add_socket("inputs", dst_def, dst.values.get(to_socket, dst_def.default))
                from_socket = src_def.name
            elif to_socket == NEW_SOCKET and dst.type_id == GROUP_OUTPUT:
                dst_def = self.owner.add_socket("outputs", src_def)
                to_socket = dst_def.name
        if not can_link(src_def, dst_def):
            raise GraphError(
                f"cannot connect {src_def.type.value} -> {dst_def.type.value} "
                f"({from_node}.{from_socket} -> {to_node}.{to_socket})"
            )
        if from_node == to_node or to_node in self.upstream(from_node):
            raise GraphError("link would create a cycle")
        link = Link(from_node, from_socket, to_node, to_socket)
        if dst_def.multi:
            # Multi-input: links are kept in the order they were made; no duplicates.
            if link not in self.links:
                self.links.append(link)
            return link
        # A normal input accepts one link: replace any existing one.
        self.links = [
            lnk for lnk in self.links if not (lnk.to_node == to_node and lnk.to_socket == to_socket)
        ]
        self.links.append(link)
        return link

    def disconnect(self, to_node: str, to_socket: str) -> None:
        """Remove every link into this input."""
        self.links = [
            lnk for lnk in self.links if not (lnk.to_node == to_node and lnk.to_socket == to_socket)
        ]

    def remove_link(self, link: Link) -> None:
        self.links = [lnk for lnk in self.links if lnk != link]

    def links_into(self, node_id: str, socket: str) -> list[Link]:
        """Links into one input, in order (several for a multi-input)."""
        return [lnk for lnk in self.links if lnk.to_node == node_id and lnk.to_socket == socket]

    def set_value(self, node_id: str, socket: str, value: Any) -> None:
        node = self._node(node_id)
        self.registry.get(node.type_id).input(socket)  # validates the name
        node.values[socket] = value

    # ---- queries -----------------------------------------------------------

    def _node(self, node_id: str) -> Node:
        try:
            return self.nodes[node_id]
        except KeyError:
            raise GraphError(f"no node '{node_id}'") from None

    def incoming(self, node_id: str) -> list[Link]:
        return [lnk for lnk in self.links if lnk.to_node == node_id]

    def outgoing(self, node_id: str) -> list[Link]:
        return [lnk for lnk in self.links if lnk.from_node == node_id]

    def upstream(self, node_id: str) -> set[str]:
        """All nodes `node_id` depends on (not including itself)."""
        seen: set[str] = set()
        stack = [lnk.from_node for lnk in self.incoming(node_id)]
        while stack:
            n = stack.pop()
            if n not in seen:
                seen.add(n)
                stack.extend(lnk.from_node for lnk in self.incoming(n))
        return seen

    def downstream(self, node_id: str) -> set[str]:
        seen: set[str] = set()
        stack = [lnk.to_node for lnk in self.outgoing(node_id)]
        while stack:
            n = stack.pop()
            if n not in seen:
                seen.add(n)
                stack.extend(lnk.to_node for lnk in self.outgoing(n))
        return seen

    def topological_order(self, targets: list[str] | None = None) -> list[str]:
        """Nodes needed for `targets` (default: all), dependencies first."""
        wanted = (
            set(self.nodes) if targets is None else set(targets).union(*(self.upstream(t) for t in targets))
        )
        order: list[str] = []
        state: dict[str, int] = {}  # 1 = visiting, 2 = done

        def visit(n: str) -> None:
            if state.get(n) == 2:
                return
            if state.get(n) == 1:
                raise GraphError("graph contains a cycle")
            state[n] = 1
            for lnk in self.incoming(n):
                visit(lnk.from_node)
            state[n] = 2
            order.append(n)

        for n in sorted(wanted):  # sorted: deterministic order
            visit(n)
        return order

    def output_nodes(self) -> list[str]:
        """Connected output nodes (viewers, exports, ...): what a run is made for.

        An output with nothing plugged in is left out, so default or spare
        outputs never produce errors."""
        out = []
        for nid, node in self.nodes.items():
            if node.type_id in self.registry and self.registry.get(node.type_id).is_sink:
                if any(True for _ in self.incoming(nid)):
                    out.append(nid)
        return sorted(out)

    def signature(self, node_id: str) -> Any:
        """Everything about a node that can change its result (not position or UI state)."""
        node = self._node(node_id)
        incoming = sorted((lnk.to_socket, lnk.from_node, lnk.from_socket) for lnk in self.incoming(node_id))
        return (node.type_id, node.values, node.muted, node.policy, incoming)

    def effective_policy(self, node_id: str) -> RunPolicy:
        node = self._node(node_id)
        return node.policy or self.registry.get(node.type_id).default_policy

    # ---- serialisation ------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        data = {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "meta": self.meta,
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "links": [lnk.to_dict() for lnk in self.links],
        }
        if self.frames:
            data["frames"] = [f.to_dict() for f in self.frames.values()]
        if self.owner is None and self.groups:
            data["groups"] = {gid: g.to_dict() for gid, g in self.groups.items()}
        return data

    def _load(self, nodes: list, links: list, strict: bool, frames: list | None = None) -> None:
        for fd in frames or []:
            frame = Frame.from_dict(fd)
            self.frames[frame.id] = frame
        for nd in nodes:
            node = Node.from_dict(nd)
            if strict and node.type_id not in self.registry:
                raise GraphError(f"unknown node type '{node.type_id}'")
            self.nodes[node.id] = node
        for ld in links:
            link = Link.from_dict(ld)
            if link.from_node in self.nodes and link.to_node in self.nodes:
                self.links.append(link)

    @classmethod
    def from_dict(cls, data: dict[str, Any], registry: NodeRegistry, strict: bool = False) -> Graph:
        """Load a graph. Unknown node types are kept (shown as 'missing'
        in the UI) unless `strict` is set, so graphs from other machines
        with different node packs still open."""
        if not isinstance(data, dict) or data.get("format") != FORMAT_NAME:
            raise GraphError("not a QNodes graph")
        try:
            version = int(data.get("version", 0))
        except (TypeError, ValueError):
            raise GraphError(f"not a QNodes graph (version {data.get('version')!r})") from None
        if version > FORMAT_VERSION:
            raise GraphError(
                f"made with a newer QNodes (graph format v{version}, this QNodes reads up to "
                f"v{FORMAT_VERSION}): update QNodes to open it"
            )
        from .nodegroups import add_groups

        g = cls(registry)
        try:
            g.meta = dict(data.get("meta") or {})
            add_groups(g, data.get("groups") or {}, strict)
            g._load(data.get("nodes") or [], data.get("links") or [], strict, data.get("frames"))
        except GraphError:
            raise
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
            # A hand-edited or damaged file: say so, instead of failing somewhere in the editor.
            raise GraphError(f"the graph file is damaged ({type(exc).__name__}: {exc})") from exc
        return g

    def missing_types(self) -> set[str]:
        graphs = [self, *(group.graph for group in self.groups.values())] if self.owner is None else [self]
        return {n.type_id for gr in graphs for n in gr.nodes.values() if n.type_id not in gr.registry}


def changed_nodes(old: Graph, new: Graph) -> set[str]:
    """Nodes of `old` whose result an edit from `old` to `new` can change:
    nodes that were edited or removed, and everything downstream of them."""
    edited = {nid for nid in old.nodes if nid not in new.nodes or old.signature(nid) != new.signature(nid)}
    dirty = set(edited)
    for nid in edited:
        dirty |= old.downstream(nid)
    return dirty
