"""A whole graph as a Processing tool: layers in, results out, chosen settings as parameters."""

import pytest

from qnodes.core import Engine, Graph, RunMode
from qnodes.core.graphtool import GraphToolError, graph_to_group, plan
from qnodes.core.nodegroups import flatten
from qnodes.core.registry import NodeType
from qnodes.core.sockets import SocketDef, SocketType


@pytest.fixture
def reg(registry):
    """The toy types plus stand-ins for the QGIS layer input and viewer nodes."""
    V = SocketType.VECTOR
    registry.register(
        NodeType(
            "qnodes.vector_input",
            "Vector Layer",
            "Input",
            [SocketDef("layer_ref", SocketType.STRING)],
            [SocketDef("layer", V)],
            lambda ctx, inp: {"layer": [1, 2, 3]},
        )
    )
    registry.register(
        NodeType(
            "qnodes.viewer",
            "Viewer",
            "Output",
            [SocketDef("layer", SocketType.ANY)],
            [],
            lambda c, i: {},
            is_output=True,
        )
    )
    return registry


def graph(reg):
    """parcels -> scale(x3) -> scale(x2) -> viewer "Result"; a spare viewer"""
    g = Graph(reg)
    g.add_node("qnodes.vector_input", id="in", label="Parcels")
    g.add_node("test.scale", id="a", values={"factor": 3})
    g.add_node("test.scale", id="b", values={"factor": 2})
    g.add_node("qnodes.viewer", id="view", label="Result")
    g.add_node("qnodes.viewer", id="spare")
    g.connect("in", "layer", "a", "features")
    g.connect("a", "features", "b", "features")
    g.connect("b", "features", "view", "layer")
    return g


def test_plan_lists_layers_results_and_settings(reg):
    p = plan(graph(reg))
    assert p.layers == ["in"] and p.results == ["view"]
    assert [(s.node_id, s.socket, s.value) for s in p.settings] == [("a", "factor", 3), ("b", "factor", 2)]


def test_graph_becomes_a_group_and_the_graph_is_unchanged(reg):
    g = graph(reg)
    before = g.to_dict()
    copy, gid = graph_to_group(g, "Scale parcels", params=[("a", "factor", "First factor")])
    assert g.to_dict() == before
    group = copy.groups[gid]
    assert group.name == "Scale parcels"
    assert [(s.name, s.display_name, s.type) for s in group.inputs] == [
        ("parcels", "Parcels", SocketType.VECTOR),
        ("first_factor", "First factor", SocketType.NUMBER),
    ]
    assert group.inputs[1].default == 3
    assert [(s.name, s.display_name) for s in group.outputs] == [("result", "Result")]
    # run it the way the tool does: something feeding the layer input, a new factor
    root = Graph(reg)
    root.groups.update(copy.groups)
    for grp in root.groups.values():
        grp.graph._root = root
    root.add_node("test.source", id="src", values={"count": 3})
    node = root.add_node("group:" + gid, id="tool", values={"first_factor": 10})
    root.connect("src", "features", "tool", "parcels")
    flat = flatten(root)
    out_node, out_socket = flat.source("tool", "result")
    results = Engine(reg).evaluate(flat.graph, [out_node], RunMode.FULL)
    assert results[out_node].outputs[out_socket] == [0, 20, 40]  # x10 then x2
    assert node.id == "tool"


def test_names_given_by_the_dialog(reg):
    copy, gid = graph_to_group(graph(reg), "T", names={"in": "Fields", "view": "Big fields"})
    group = copy.groups[gid]
    assert [s.name for s in group.inputs] == ["fields"] and [s.name for s in group.outputs] == ["big_fields"]


def test_needs_a_result(reg):
    g = graph(reg)
    g.remove_node("view")
    with pytest.raises(GraphToolError, match="viewer or an export"):
        graph_to_group(g, "T")
