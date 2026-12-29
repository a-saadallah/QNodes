"""Node groups: a part of a graph packed into one node, like Blender's node groups.

A group is defined once per graph file (``Graph.groups``) and used by any number of
group nodes (type id ``group:<id>``), also inside other groups. Inside, a Group
Input node hands the group node's inputs to the inner nodes and a Group Output
node collects what the group gives back. Both have an empty "+" socket: linking
to it adds a socket to the group.

Runs never see groups: ``flatten`` expands every group node into its inner nodes
(ids ``<group node id>/<inner id>``), so caching, sampling and Stop work as for
any other node.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from .registry import NodeContext, NodeRegistry, NodeType
from .sockets import SocketDef, SocketType

GROUP_PREFIX = "group:"
GROUP_INPUT = "qnodes.group_input"
GROUP_OUTPUT = "qnodes.group_output"
NEW_SOCKET = "__new__"  # the empty "+" socket of Group Input / Group Output
CATEGORY = "Group"
LIBRARY_CATEGORY = "Group / Library"
IO_TYPES = (GROUP_INPUT, GROUP_OUTPUT)
# A reroute point: a dot on a link to route it. Never runs: runs link around it (see flatten).
REROUTE = "qnodes.reroute"
REROUTE_IN, REROUTE_OUT = "input", "output"

# Socket hints that still make sense on a group node (others refer to sibling sockets).
_KEPT_META = {
    "widget",
    "choices",
    "multiple",
    "static_strings",
    "min",
    "max",
    "extension",
    "multiline",
    "layer_type",
    "format",
    "accepts",
    "filter",
}
_SIBLING_WIDGETS = {"field", "field_name", "band"}  # need the node's own layer input


def _no_compute(ctx: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
    raise RuntimeError("group nodes are expanded before a run")  # see flatten()


def reroute_type() -> NodeType:
    return NodeType(
        REROUTE,
        "Reroute",
        "Layout",
        [SocketDef(REROUTE_IN, SocketType.ANY, label="In")],
        [SocketDef(REROUTE_OUT, SocketType.ANY, label="Out")],
        _no_compute,
        description="A point on a link, to route it neatly. Passes on what arrives; never runs.",
    )


def reroute_source(graph, node_id: str, socket: str) -> tuple[str, str] | None:
    """Through reroute points: the node output that really feeds (node_id, socket) of `graph`,
    or None for a reroute with nothing linked into it."""
    seen = set()
    while node_id in graph.nodes and graph.nodes[node_id].type_id == REROUTE and node_id not in seen:
        seen.add(node_id)
        links = graph.links_into(node_id, REROUTE_IN)
        if not links:
            return None
        node_id, socket = links[0].from_node, links[0].from_socket
    return None if node_id in seen else (node_id, socket)


def reroute_def(graph, node_id: str) -> SocketDef | None:
    """What a reroute passes on: the output it is fed from, or None (nothing linked, unknown)."""
    src = reroute_source(graph, node_id, REROUTE_OUT)
    if src is None or src[0] not in graph.nodes:
        return None
    try:
        return graph.registry.get(graph.nodes[src[0]].type_id).output(src[1])
    except KeyError:
        return None


def interface_socket(name: str, sdef: SocketDef, default: Any = None) -> SocketDef:
    """A group socket made like `sdef` (type, label, hints), under a new name."""
    meta = {}
    for key, value in sdef.meta.items():
        if key not in _KEPT_META:
            continue
        if key == "widget" and value in _SIBLING_WIDGETS:
            continue
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            continue
        meta[key] = value
    return SocketDef(
        name, sdef.type, label=sdef.display_name, default=default, optional=sdef.optional, meta=meta
    )


def socket_to_dict(s: SocketDef) -> dict[str, Any]:
    d: dict[str, Any] = {"name": s.name, "type": s.type.value}
    if s.label:
        d["label"] = s.label
    if s.default is not None:
        d["default"] = s.default
    if s.optional:
        d["optional"] = True
    if s.meta:
        d["meta"] = s.meta
    return d


def socket_from_dict(d: dict[str, Any]) -> SocketDef:
    return SocketDef(
        d["name"],
        SocketType(d.get("type", "any")),
        label=d.get("label"),
        default=d.get("default"),
        optional=bool(d.get("optional", False)),
        meta=dict(d.get("meta", {})),
    )


def unique_name(base: str, taken: set[str]) -> str:
    base = re.sub(r"\W+", "_", base.strip().lower()).strip("_") or "socket"
    if base == NEW_SOCKET.strip("_"):
        base = "socket"
    name, i = base, 2
    while name in taken:
        name, i = f"{base}_{i}", i + 1
    return name


@dataclass
class Group:
    id: str
    name: str
    graph: Any  # Graph (inner nodes, Group Input / Group Output)
    inputs: list[SocketDef] = field(default_factory=list)
    outputs: list[SocketDef] = field(default_factory=list)

    @property
    def type_id(self) -> str:
        return GROUP_PREFIX + self.id

    def sockets(self, kind: str) -> list[SocketDef]:
        return self.inputs if kind == "inputs" else self.outputs

    def add_socket(self, kind: str, like: SocketDef, default: Any = None) -> SocketDef:
        sockets = self.sockets(kind)
        new = interface_socket(unique_name(like.display_name, {s.name for s in sockets}), like, default)
        sockets.append(new)
        return new

    def to_dict(self) -> dict[str, Any]:
        inner = self.graph.to_dict()
        return {
            "name": self.name,
            "inputs": [socket_to_dict(s) for s in self.inputs],
            "outputs": [socket_to_dict(s) for s in self.outputs],
            "nodes": inner["nodes"],
            "links": inner["links"],
            **({"frames": inner["frames"]} if inner.get("frames") else {}),
        }


def group_id_of(type_id: str) -> str | None:
    return type_id[len(GROUP_PREFIX) :] if type_id.startswith(GROUP_PREFIX) else None


class GroupRegistry:
    """Node types as one graph sees them: the shared registry, plus a node type for
    each group of the graph file, plus Group Input / Group Output inside a group."""

    def __init__(self, base: NodeRegistry, groups: dict[str, Group], owner: Group | None = None) -> None:
        self.base = base
        self.groups = groups
        self.owner = owner

    # what NodeRegistry offers, for code that only reads node types
    @property
    def manifests(self) -> dict[str, Any]:
        return self.base.manifests

    @property
    def output_sampler(self):
        return self.base.output_sampler

    def group_type(self, group: Group) -> NodeType:
        return NodeType(
            id=group.type_id,
            label=group.name,
            category=CATEGORY,
            inputs=list(group.inputs),
            outputs=list(group.outputs),
            compute=_no_compute,
            description=f"Node group with {len(group.graph.nodes)} nodes. Double-click to edit it.",
        )

    def _io_type(self, type_id: str) -> NodeType:
        new = SocketDef(NEW_SOCKET, SocketType.ANY, label=" ", optional=True, meta={"new_socket": True})
        owner = self.owner
        if type_id == GROUP_INPUT:
            outputs = [*(owner.inputs if owner else []), new]
            return NodeType(GROUP_INPUT, "Group Input", CATEGORY, [], outputs, _no_compute)
        inputs = [*(owner.outputs if owner else []), new]
        return NodeType(GROUP_OUTPUT, "Group Output", CATEGORY, inputs, [], _no_compute, is_output=False)

    def library_type(self, entry) -> NodeType:
        return NodeType(
            id=entry.type_id,
            label=entry.name,
            category=LIBRARY_CATEGORY,
            inputs=list(entry.inputs),
            outputs=list(entry.outputs),
            compute=_no_compute,
            description=f"From {entry.source or 'the library'}: {entry.node_count} nodes ({entry.path}).",
        )

    def _library_entries(self) -> list:
        """Library groups that can be added here: not already in the graph file, and not
        holding the group being edited (it would contain itself)."""
        from . import grouplib

        out = []
        for entry in grouplib.current().entries():
            if entry.id in self.groups:
                continue  # listed as a group of this graph
            if self.owner is not None and (entry.id == self.owner.id or self.owner.id in entry.uses()):
                continue
            out.append(entry)
        return out

    def get(self, type_id: str) -> NodeType:
        from . import grouplib

        lib_id = grouplib.library_id(type_id)
        if lib_id is not None:
            entry = grouplib.current().get(lib_id)
            if entry is None:
                raise KeyError(f"unknown node type '{type_id}'")
            return self.library_type(entry)
        gid = group_id_of(type_id)
        if gid is not None:
            group = self.groups.get(gid)
            if group is None:
                raise KeyError(f"unknown node type '{type_id}'")
            return self.group_type(group)
        if type_id in IO_TYPES and self.owner is not None:
            return self._io_type(type_id)
        if type_id == REROUTE:
            return reroute_type()
        return self.base.get(type_id)

    def __contains__(self, type_id: str) -> bool:
        from . import grouplib

        lib_id = grouplib.library_id(type_id)
        if lib_id is not None:
            return grouplib.current().get(lib_id) is not None
        gid = group_id_of(type_id)
        if gid is not None:
            return gid in self.groups
        if type_id in IO_TYPES:
            return self.owner is not None
        if type_id == REROUTE:
            return True
        return type_id in self.base

    def __iter__(self):
        """Every node type the add-node search may offer here (groups, not the I/O nodes)."""
        yield from self.base
        yield reroute_type()
        for group in self.groups.values():
            if group is not self.owner and not contains_group(self.groups, group.id, self.owner):
                yield self.group_type(group)
        for entry in self._library_entries():
            yield self.library_type(entry)

    def __len__(self) -> int:
        return len(self.base) + len(self.groups) + 1

    def register(self, node_type: NodeType, replace: bool = False) -> None:
        self.base.register(node_type, replace)

    def categories(self) -> dict[str, list[NodeType]]:
        out: dict[str, list[NodeType]] = {}
        for t in self:
            out.setdefault(t.category, []).append(t)
        return out


def contains_group(groups: dict[str, Group], gid: str, target: Group | None) -> bool:
    """Does group `gid` use `target` (directly or deeper)? Such a group may not go inside
    `target`: it would contain itself."""
    if target is None:
        return False
    todo, seen = [gid], set()
    while todo:
        current = todo.pop()
        if current == target.id:
            return True
        if current in seen or current not in groups:
            continue
        seen.add(current)
        todo.extend(
            g for n in groups[current].graph.nodes.values() if (g := group_id_of(n.type_id)) is not None
        )
    return False


def base_registry(registry: Any) -> NodeRegistry:
    return registry.base if isinstance(registry, GroupRegistry) else registry


def add_groups(root, raw: dict[str, Any], strict: bool = False) -> list[str]:
    """Load saved groups (``to_dict`` form) into `root` (a top graph); groups it already
    has are kept as they are. Returns the ids added."""
    added = [gid for gid in raw if gid not in root.groups]
    for gid in added:  # all defined first: groups may use each other
        gd = raw[gid]
        group = Group(
            gid,
            str(gd.get("name") or "Group"),
            None,
            [socket_from_dict(s) for s in gd.get("inputs", [])],
            [socket_from_dict(s) for s in gd.get("outputs", [])],
        )
        group.graph = type(root)(root.registry, groups=root.groups, owner=group, root=root)
        root.groups[gid] = group
    for gid in added:
        gd = raw[gid]
        root.groups[gid].graph._load(gd.get("nodes", []), gd.get("links", []), strict, gd.get("frames"))
    return added


def groups_used(groups: dict[str, Group], type_ids) -> list[str]:
    """Ids of the groups these node types use, with the groups those use, and so on."""
    out: list[str] = []
    todo = [gid for t in type_ids if (gid := group_id_of(t)) is not None]
    while todo:
        gid = todo.pop()
        if gid in out or gid not in groups:
            continue
        out.append(gid)
        todo.extend(g for n in groups[gid].graph.nodes.values() if (g := group_id_of(n.type_id)) is not None)
    return out


def inside_itself(graph, type_id: str) -> bool:
    """Would a node of `type_id` in `graph` put a group inside itself?"""
    gid = group_id_of(type_id)
    return gid is not None and graph.owner is not None and contains_group(graph.groups, gid, graph.owner)


# ---- making and taking apart groups -----------------------------------------------------------


def new_group_name(groups: dict[str, Group]) -> str:
    taken = {g.name for g in groups.values()}
    i = 1
    while f"Group {i}" in taken:
        i += 1
    return f"Group {i}"


def make_group(graph, node_ids: list[str], name: str | None = None):
    """Pack `node_ids` of `graph` into a new group; returns the new group node.

    Links into the selection become group inputs (one per outside output that feeds
    it), links out of it group outputs (one per inner output that is used outside).
    """
    from .graph import Graph, GraphError, Link

    picked = [nid for nid in dict.fromkeys(node_ids) if nid in graph.nodes]
    picked = [nid for nid in picked if graph.nodes[nid].type_id not in IO_TYPES]
    if not picked:
        raise GraphError("select the nodes to group")
    chosen = set(picked)
    groups = graph.groups
    group = Group(uuid.uuid4().hex[:12], name or new_group_name(groups), None)
    inner = Graph(base_registry(graph.registry), groups=groups, owner=group, root=graph.root)
    group.graph = inner
    reg = graph.registry

    xs = [graph.nodes[n].position[0] for n in picked]
    ys = [graph.nodes[n].position[1] for n in picked]
    left, right, mid_y = min(xs), max(xs), (min(ys) + max(ys)) / 2
    for nid in picked:
        inner.nodes[nid] = copy.deepcopy(graph.nodes[nid])

    gin = inner.add_node(GROUP_INPUT, position=(left - 260.0, mid_y))
    gout = inner.add_node(GROUP_OUTPUT, position=(right + 260.0, mid_y))

    entering: dict[tuple[str, str], str] = {}  # outside (node, socket) -> group input name
    leaving: dict[tuple[str, str], str] = {}  # inside (node, socket) -> group output name
    outside_in: list[tuple[str, str, Link]] = []
    outside_out: list[tuple[str, Link]] = []
    for link in graph.links:
        src_in, dst_in = link.from_node in chosen, link.to_node in chosen
        if src_in and dst_in:
            inner.links.append(link)
        elif dst_in:  # into the group
            key = (link.from_node, link.from_socket)
            if key not in entering:
                like = reg.get(graph.nodes[link.to_node].type_id).input(link.to_socket)
                src_def = reg.get(graph.nodes[link.from_node].type_id).output(link.from_socket)
                like = SocketDef(like.name, src_def.type, like.label, None, like.optional, like.meta)
                entering[key] = group.add_socket("inputs", like).name
            inner.links.append(Link(gin.id, entering[key], link.to_node, link.to_socket))
            outside_in.append((link.from_node, link.from_socket, link))
        elif src_in:  # out of the group
            key = (link.from_node, link.from_socket)
            if key not in leaving:
                like = reg.get(graph.nodes[link.from_node].type_id).output(link.from_socket)
                leaving[key] = group.add_socket("outputs", like).name
                inner.links.append(Link(link.from_node, link.from_socket, gout.id, leaving[key]))
            outside_out.append((leaving[key], link))

    groups[group.id] = group
    for nid in picked:
        graph.remove_node(nid)
    node = graph.add_node(group.type_id, position=((left + right) / 2, mid_y))
    for (src, sock), name_ in entering.items():
        graph.links.append(Link(src, sock, node.id, name_))
    for name_, link in outside_out:
        graph.links.append(Link(node.id, name_, link.to_node, link.to_socket))
    return node


def ungroup(graph, node_id: str) -> list[str]:
    """Put a group node's inner nodes back in its place; returns their new ids.
    The group stays defined while other group nodes use it."""
    from .graph import GraphError, Link

    node = graph.nodes.get(node_id)
    gid = group_id_of(node.type_id) if node is not None else None
    group = graph.groups.get(gid) if gid else None
    if group is None:
        raise GraphError("not a group node")
    inner = group.graph
    ins = [n for n in inner.nodes.values() if n.type_id == GROUP_INPUT]
    outs = [n for n in inner.nodes.values() if n.type_id == GROUP_OUTPUT]
    regular = [n for n in inner.nodes.values() if n.type_id not in IO_TYPES]
    io_ids = {n.id for n in ins + outs}

    # where the inner nodes go: centred on the group node
    if regular:
        cx = sum(n.position[0] for n in regular) / len(regular)
        cy = sum(n.position[1] for n in regular) / len(regular)
    else:
        cx, cy = node.position
    dx, dy = node.position[0] - cx, node.position[1] - cy
    remap = {}
    for n in regular:
        new = copy.deepcopy(n)
        new.id = n.id if n.id not in graph.nodes else uuid.uuid4().hex[:12]
        new.position = (n.position[0] + dx, n.position[1] + dy)
        remap[n.id] = new.id
        graph.nodes[new.id] = new

    feeds = {lnk.to_socket: lnk for lnk in graph.links if lnk.to_node == node_id}
    for link in inner.links:
        if link.from_node in remap and link.to_node in remap:
            graph.links.append(
                Link(remap[link.from_node], link.from_socket, remap[link.to_node], link.to_socket)
            )
        elif link.from_node in io_ids and link.to_node in remap:  # from Group Input
            outer = feeds.get(link.from_socket)
            if outer is not None:
                graph.links.append(
                    Link(outer.from_node, outer.from_socket, remap[link.to_node], link.to_socket)
                )
            elif link.from_socket in node.values:
                graph.nodes[remap[link.to_node]].values[link.to_socket] = node.values[link.from_socket]
    sources = {lnk.to_socket: lnk for lnk in inner.links if lnk.to_node in io_ids}
    for link in [lnk for lnk in graph.links if lnk.from_node == node_id]:
        src = sources.get(link.from_socket)
        if src is None:
            continue
        if src.from_node in remap:
            graph.links.append(Link(remap[src.from_node], src.from_socket, link.to_node, link.to_socket))
        else:  # Group Input straight to Group Output
            outer = feeds.get(src.from_socket)
            if outer is not None:
                graph.links.append(Link(outer.from_node, outer.from_socket, link.to_node, link.to_socket))
    graph.remove_node(node_id)
    if not uses_group(graph.root, gid):
        del graph.groups[gid]
    return list(remap.values())


def uses_group(root, gid: str) -> bool:
    graphs = [root, *(g.graph for g in root.groups.values() if g.id != gid)]
    return any(group_id_of(n.type_id) == gid for g in graphs for n in g.nodes.values())


def remove_unused_sockets(graph) -> list[str]:
    """Inside a group: drop the group's sockets nothing is linked to inside; returns their names."""
    group = graph.owner
    if group is None:
        return []
    io = {n.id: n.type_id for n in graph.nodes.values() if n.type_id in IO_TYPES}
    used_in = {lnk.from_socket for lnk in graph.links if io.get(lnk.from_node) == GROUP_INPUT}
    used_out = {lnk.to_socket for lnk in graph.links if io.get(lnk.to_node) == GROUP_OUTPUT}
    gone = [s.name for s in group.inputs if s.name not in used_in]
    gone += [s.name for s in group.outputs if s.name not in used_out]
    group.inputs[:] = [s for s in group.inputs if s.name in used_in]
    group.outputs[:] = [s for s in group.outputs if s.name in used_out]
    # links to the removed sockets of every group node using this group
    keep_in = {s.name for s in group.inputs}
    keep_out = {s.name for s in group.outputs}
    root = graph.root
    for g in [root, *(x.graph for x in root.groups.values())]:
        users = {n.id for n in g.nodes.values() if n.type_id == group.type_id}
        g.links = [
            lnk
            for lnk in g.links
            if not (lnk.to_node in users and lnk.to_socket not in keep_in)
            and not (lnk.from_node in users and lnk.from_socket not in keep_out)
        ]
    return gone


def rename_socket(group: Group, kind: str, name: str, label: str) -> bool:
    """Show a group socket under another name (its id stays, so links are kept)."""
    sockets = group.sockets(kind)
    for i, s in enumerate(sockets):
        if s.name == name:
            label = label.strip()
            if not label or label == s.display_name:
                return False
            sockets[i] = dataclasses.replace(s, label=label)
            return True
    return False


def unused_groups(root) -> list[str]:
    """Groups no node of the graph file uses (directly or through other groups)."""
    used = set(groups_used(root.groups, [n.type_id for n in root.nodes.values()]))
    return [gid for gid in root.groups if gid not in used]


def remove_unused_groups(root) -> list[str]:
    gone = unused_groups(root)
    for gid in gone:
        del root.groups[gid]
    return gone


# ---- runs: groups expanded into plain nodes ----------------------------------------------------


@dataclass
class Flat:
    graph: Any  # Graph without group nodes
    # (flat id of a group node or Group Input, socket) -> (flat id, socket) that really makes it
    alias: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)

    def source(self, node_id: str, socket: str) -> tuple[str, str]:
        return self.alias.get((node_id, socket), (node_id, socket))


class _Value:
    """An unlinked group input: its value goes straight into the inner nodes."""

    def __init__(self, value: Any) -> None:
        self.value = value


def flatten(root) -> Flat:
    """The graph as it runs: every group node replaced by its inner nodes."""
    from .graph import Graph, GraphError, Link, Node

    flat = Graph(base_registry(root.registry))
    flat.meta = dict(root.meta)
    alias: dict[tuple[str, str], tuple[str, str]] = {}

    def expand(graph, prefix: str, inputs: dict[str, Any], stack: tuple[str, ...]) -> dict[str, Any]:
        """Add `graph`'s nodes under `prefix`; returns what its Group Output receives."""
        done: dict[str, dict[str, Any]] = {}  # group node id -> its outputs

        def source(node_id: str, socket: str, seen: frozenset = frozenset()) -> Any:
            node = graph.nodes[node_id]
            if node.type_id == GROUP_INPUT:
                return inputs.get(socket)
            if node.type_id == REROUTE:  # what feeds the reroute
                links = graph.links_into(node_id, REROUTE_IN)
                if not links or node_id in seen or links[0].from_node not in graph.nodes:
                    return None
                return source(links[0].from_node, links[0].from_socket, seen | {node_id})
            gid = group_id_of(node.type_id)
            if gid is not None and gid in graph.groups:
                if node_id not in done:
                    done[node_id] = instance(node)
                return done[node_id].get(socket)
            return (prefix + node_id, socket)

        def instance(node) -> dict[str, Any]:
            group = graph.groups[group_id_of(node.type_id)]
            if group.id in stack:
                raise GraphError(f"group '{group.name}' contains itself")
            feeds: dict[str, Any] = {}
            for s in group.inputs:
                links = graph.links_into(node.id, s.name)
                if links:
                    feeds[s.name] = source(links[0].from_node, links[0].from_socket)
                else:
                    feeds[s.name] = _Value(node.values.get(s.name, s.default))
            if node.muted:  # bypass: each output takes the first input of its type
                out = {}
                for o in group.outputs:
                    match = next((i for i in group.inputs if i.type == o.type), None)
                    out[o.name] = feeds.get(match.name) if match else None
            else:
                out = expand(group.graph, f"{prefix}{node.id}/", feeds, (*stack, group.id))
            for name, value in out.items():
                if isinstance(value, tuple):
                    alias[(prefix + node.id, name)] = value
            return out

        for node in graph.nodes.values():
            if node.type_id == REROUTE:
                value = source(node.id, REROUTE_OUT)
                if isinstance(value, tuple):
                    alias[(prefix + node.id, REROUTE_OUT)] = value
                continue
            if node.type_id in IO_TYPES:
                if node.type_id == GROUP_INPUT:
                    for name, value in inputs.items():
                        if isinstance(value, tuple):
                            alias[(prefix + node.id, name)] = value
                continue
            gid = group_id_of(node.type_id)
            if gid is not None and gid in graph.groups:
                if node.id not in done:
                    done[node.id] = instance(node)
                continue
            copy_ = Node(
                type_id=node.type_id,
                id=prefix + node.id,
                values=copy.deepcopy(node.values),
                position=node.position,
                policy=node.policy,
                label=node.label,
                muted=node.muted,
            )
            flat.nodes[copy_.id] = copy_
        out: dict[str, Any] = {}
        for link in graph.links:
            target = graph.nodes.get(link.to_node)
            if target is None or link.from_node not in graph.nodes:
                continue
            if target.type_id == GROUP_OUTPUT:
                out[link.to_socket] = source(link.from_node, link.from_socket)
                continue
            if target.type_id in (GROUP_INPUT, REROUTE) or group_id_of(target.type_id) in graph.groups:
                continue  # group nodes take their inputs in instance(), reroutes in source()
            value = source(link.from_node, link.from_socket)
            if isinstance(value, tuple):
                flat.links.append(Link(value[0], value[1], prefix + link.to_node, link.to_socket))
            elif isinstance(value, _Value):
                flat.nodes[prefix + link.to_node].values[link.to_socket] = copy.deepcopy(value.value)
        return out

    expand(root, "", {}, ())
    return Flat(flat, alias)


def combined_result(results: list):
    """One status for a group node from its inner nodes' results: an error if any failed,
    running / waiting before done, cached only when nothing ran; times add up."""
    from .engine import NodeResult, Status

    statuses = {r.status for r in results}
    seconds = sum(r.seconds for r in results if r.has_outputs)
    label = next((r.sampling_label for r in results if r.sampling_label), "")
    for status in (Status.ERROR, Status.UNAVAILABLE, Status.CANCELED, Status.BLOCKED, Status.SKIPPED):
        if status in statuses:
            error = next((r.error for r in results if r.status == status and r.error), None)
            return NodeResult(status, error=error, seconds=seconds, sampling_label=label)
    status = Status.CACHED if statuses == {Status.CACHED} else Status.OK
    return NodeResult(status, seconds=seconds, sampling_label=label)


def flat_prefix(path: list[str]) -> str:
    return "".join(f"{p}/" for p in path)


__all__ = [
    "GROUP_PREFIX",
    "GROUP_INPUT",
    "GROUP_OUTPUT",
    "NEW_SOCKET",
    "REROUTE",
    "Group",
    "GroupRegistry",
    "Flat",
    "flatten",
    "make_group",
    "ungroup",
    "remove_unused_sockets",
]
