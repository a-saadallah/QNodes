"""A whole graph as a Processing tool: the graph becomes one node group whose inputs
are the graph's layers (plus chosen settings) and whose outputs are what its viewers
and exports show. The group is saved to the group library, which offers every group
in the Processing Toolbox (qgis_nodes/processing_provider.py). The graph itself is
never changed: the work is done on a copy.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any

from .graph import Graph, GraphError, Link
from .nodegroups import (
    GROUP_INPUT,
    GROUP_OUTPUT,
    IO_TYPES,
    NEW_SOCKET,
    Group,
    base_registry,
    group_id_of,
    make_group,
    unique_name,
)
from .sockets import SocketType as T

INPUT_TYPES = {"qnodes.vector_input", "qnodes.raster_input", "qnodes.pointcloud_input"}
RESULT_TYPES = {"qnodes.viewer", "qnodes.export"}
VALUE_TYPES = {T.NUMBER, T.INTEGER, T.BOOL, T.STRING, T.FIELD, T.CRS, T.EXTENT, T.FILE}


class GraphToolError(GraphError):
    pass


@dataclass
class Setting:
    """A node value that could become a tool parameter."""

    node_id: str
    socket: str
    node_label: str
    label: str  # the socket's display name
    value: Any
    type: T
    choices: tuple = ()

    @property
    def shown(self) -> Any:
        """The value as people see it (a choice's text, not its index)."""
        if self.choices and isinstance(self.value, int) and not isinstance(self.value, bool):
            if 0 <= self.value < len(self.choices):
                return self.choices[self.value]
        return self.value


@dataclass
class Plan:
    layers: list[str]  # input node ids that become layer parameters
    results: list[str]  # viewer / export node ids that become outputs
    settings: list[Setting]


def node_label(graph: Graph, node_id: str) -> str:
    node = graph.nodes[node_id]
    if node.label:
        return node.label
    try:
        return graph.registry.get(node.type_id).label
    except KeyError:
        return node.type_id


def plan(graph: Graph) -> Plan:
    """What the tool would have, for a top graph."""
    layers = sorted(n for n, node in graph.nodes.items() if node.type_id in INPUT_TYPES and graph.outgoing(n))
    results = sorted(
        n for n, node in graph.nodes.items() if node.type_id in RESULT_TYPES and graph.incoming(n)
    )
    settings: list[Setting] = []
    for nid, node in graph.nodes.items():
        if node.type_id in INPUT_TYPES | RESULT_TYPES | set(IO_TYPES):
            continue
        try:
            node_type = graph.registry.get(node.type_id)
        except KeyError:
            continue
        linked = {lnk.to_socket for lnk in graph.incoming(nid)}
        for s in node_type.inputs:
            if s.name in linked or s.multi or (s.type not in VALUE_TYPES and not s.meta.get("choices")):
                continue
            settings.append(
                Setting(
                    nid,
                    s.name,
                    node_label(graph, nid),
                    s.display_name,
                    node.values.get(s.name, s.default),
                    s.type,
                    tuple(str(c) for c in s.meta.get("choices") or ()),
                )
            )
    settings.sort(key=lambda s: (s.node_label.lower(), s.node_id))
    return Plan(layers, results, settings)


def _rename(graph: Graph, group: Group, group_node: str, kind: str, old: str, label: str) -> str:
    """Give a group socket a new name (the tool's parameter / output key) and label."""
    sockets = group.sockets(kind)
    new = unique_name(label, {s.name for s in sockets if s.name != old})
    i = next(i for i, s in enumerate(sockets) if s.name == old)
    sockets[i] = dataclasses.replace(sockets[i], name=new, label=label.strip() or None)
    inner = group.graph
    io_type = GROUP_INPUT if kind == "inputs" else GROUP_OUTPUT
    io_ids = {n for n, node in inner.nodes.items() if node.type_id == io_type}

    def fix(link: Link) -> Link:
        if kind == "inputs" and link.from_node in io_ids and link.from_socket == old:
            return dataclasses.replace(link, from_socket=new)
        if kind == "outputs" and link.to_node in io_ids and link.to_socket == old:
            return dataclasses.replace(link, to_socket=new)
        return link

    inner.links = [fix(lnk) for lnk in inner.links]
    if kind == "inputs":  # the outside links of the group node
        graph.links = [
            dataclasses.replace(lnk, to_socket=new)
            if lnk.to_node == group_node and lnk.to_socket == old
            else lnk
            for lnk in graph.links
        ]
    else:
        graph.links = [
            dataclasses.replace(lnk, from_socket=new)
            if lnk.from_node == group_node and lnk.from_socket == old
            else lnk
            for lnk in graph.links
        ]
    return new


def graph_to_group(
    root: Graph,
    name: str,
    params: list[tuple[str, str, str]] | None = None,
    names: dict[str, str] | None = None,
) -> tuple[Graph, str]:
    """A copy of `root` with everything but its layer inputs and results packed into one
    group named `name`; returns (the copy, the group id) for ``Library.save``.

    `params`: (node id, socket, parameter name) of node values that become parameters.
    `names`: node id -> name for layer inputs and results (default: their labels).
    """
    names = names or {}
    copy = Graph.from_dict(root.to_dict(), base_registry(root.registry))
    p = plan(copy)
    if not p.results:
        raise GraphToolError("add a viewer or an export: they say what the tool gives back")
    keep_out = set(INPUT_TYPES | RESULT_TYPES)
    picked = [n for n, node in copy.nodes.items() if node.type_id not in keep_out]
    if not picked:
        raise GraphToolError("the graph has no nodes between its layers and its results")
    group_node = make_group(copy, picked, name=name.strip() or "Tool")
    group = copy.groups[group_id_of(group_node.type_id)]

    for link in [lnk for lnk in copy.links if lnk.to_node == group_node.id]:
        src = copy.nodes[link.from_node]
        if src.type_id in INPUT_TYPES and any(s.name == link.to_socket for s in group.inputs):
            label = names.get(src.id) or node_label(copy, src.id)
            _rename(copy, group, group_node.id, "inputs", link.to_socket, label)
    done: set[str] = set()
    for link in sorted(
        (lnk for lnk in copy.links if lnk.from_node == group_node.id),
        key=lambda lnk: p.results.index(lnk.to_node),
    ):
        if link.from_socket in done or link.to_node not in p.results:
            continue
        label = names.get(link.to_node) or node_label(copy, link.to_node)
        new = _rename(copy, group, group_node.id, "outputs", link.from_socket, label)
        done.add(new)
    if not group.outputs:
        raise GraphToolError(
            "no result of the graph comes from its nodes (a layer goes straight to a viewer)"
        )

    inner = group.graph
    gin = next(n for n, node in inner.nodes.items() if node.type_id == GROUP_INPUT)
    for node_id, socket, label in params or []:
        if node_id not in inner.nodes:
            raise GraphToolError(f"no node '{node_id}' in the graph")
        before = {s.name for s in group.inputs}
        inner.connect(gin, NEW_SOCKET, node_id, socket)
        (added,) = [s.name for s in group.inputs if s.name not in before]
        if label.strip():
            _rename(copy, group, group_node.id, "inputs", added, label)
    return copy, group.id
