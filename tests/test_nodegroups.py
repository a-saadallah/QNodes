"""Node groups: making, saving, nesting, taking apart, and running (flattened)."""

import pytest

from qnodes.core import Engine, Graph, GraphError, RunMode, SamplingMode, SamplingSettings, Status
from qnodes.core.nodegroups import (
    GROUP_INPUT,
    GROUP_OUTPUT,
    NEW_SOCKET,
    flatten,
    make_group,
    remove_unused_sockets,
    ungroup,
)


def chain(registry):
    """src -> scale(x3) -> scale(x2) -> total -> (nothing) ; scale2 -> view"""
    g = Graph(registry)
    g.add_node("test.source", id="src", values={"count": 4})
    g.add_node("test.scale", id="a", values={"factor": 3}, position=(100.0, 0.0))
    g.add_node("test.scale", id="b", values={"factor": 2}, position=(200.0, 0.0))
    g.add_node("test.view", id="view")
    g.connect("src", "features", "a", "features")
    g.connect("a", "features", "b", "features")
    g.connect("b", "features", "view", "features")
    return g


def run(graph, registry, mode=RunMode.FULL):
    flat = flatten(graph)
    sampling = SamplingSettings(mode=SamplingMode.RANDOM, fraction=0.5, seed=1)
    results = Engine(registry).evaluate(flat.graph, None, mode, sampling)  # every node
    return flat, results


def test_group_keeps_the_result(registry):
    g = chain(registry)
    _, before = run(g, registry)
    node = make_group(g, ["a", "b"])
    group = g.groups[node.type_id.split(":", 1)[1]]
    assert set(g.nodes) == {"src", "view", node.id}
    assert [s.type.value for s in group.inputs] == ["vector"] and len(group.outputs) == 1
    assert {n.type_id for n in group.graph.nodes.values()} == {"test.scale", GROUP_INPUT, GROUP_OUTPUT}
    assert g.registry.get(node.type_id).label == group.name == "Group 1"
    flat, after = run(g, registry)
    assert f"{node.id}/a" in flat.graph.nodes and f"{node.id}/b" in flat.graph.nodes
    assert after[f"{node.id}/b"].outputs == before["b"].outputs == {"features": [0, 6, 12, 18]}
    # the group node's output is the inner node that makes it
    assert flat.source(node.id, group.outputs[0].name) == (f"{node.id}/b", "features")


def test_save_load_and_two_users_share_one_group(registry):
    g = chain(registry)
    node = make_group(g, ["a", "b"])
    g.add_node(node.type_id, id="again")
    g.connect("src", "features", "again", g.registry.get(node.type_id).inputs[0].name)
    g.add_node("test.total", id="tot")
    g.connect("again", g.registry.get(node.type_id).outputs[0].name, "tot", "features")
    data = g.to_dict()
    assert list(data["groups"]) == [node.type_id.split(":", 1)[1]]
    loaded = Graph.from_dict(data, registry)
    assert loaded.to_dict() == data
    gid = node.type_id.split(":", 1)[1]
    assert loaded.groups[gid].graph.root is loaded and loaded.missing_types() == set()
    # editing the group changes both users
    inner = loaded.groups[gid].graph
    inner.nodes["a"].values["factor"] = 10
    flat, res = run(loaded, registry)
    assert res["tot"].outputs["value"] == sum(x * 20 for x in range(4))
    assert res[f"{node.id}/b"].outputs["features"] == [0, 20, 40, 60]


def test_unlinked_group_input_uses_the_group_node_value(registry):
    g = Graph(registry)
    g.add_node("test.source", id="src", values={"count": 3})
    g.add_node("test.scale", id="s", values={"factor": 5})
    g.add_node("test.view", id="v")
    g.connect("src", "features", "s", "features")
    g.connect("s", "features", "v", "features")
    node = make_group(g, ["s"])
    group = g.groups[node.type_id[6:]]
    inner = group.graph
    gin = next(n.id for n in inner.nodes.values() if n.type_id == GROUP_INPUT)
    inner.connect(gin, NEW_SOCKET, "s", "factor")  # the "+" socket: a new group input
    factor = group.inputs[-1]
    assert factor.type.value == "number" and factor.default == 5 and factor.label == "Factor"
    assert node.values.get(factor.name) is None  # added later: the group's default applies
    _, res = run(g, registry)
    assert res[f"{node.id}/s"].outputs["features"] == [0, 5, 10]
    node.values[factor.name] = 7
    _, res = run(g, registry)
    assert res[f"{node.id}/s"].outputs["features"] == [0, 7, 14]


def test_new_output_socket_and_unused_sockets(registry):
    g = chain(registry)
    node = make_group(g, ["a", "b"])
    group = g.groups[node.type_id[6:]]
    inner = group.graph
    gout = next(n.id for n in inner.nodes.values() if n.type_id == GROUP_OUTPUT)
    inner.connect("a", "features", gout, NEW_SOCKET)
    assert len(group.outputs) == 2
    g.add_node("test.total", id="t")
    g.connect(node.id, group.outputs[1].name, "t", "features")
    _, res = run(g, registry)
    assert res["t"].outputs["value"] == sum(x * 3 for x in range(4))
    inner.links = [lnk for lnk in inner.links if lnk.to_socket != group.outputs[1].name]
    gone = remove_unused_sockets(inner)
    assert len(gone) == 1 and len(group.outputs) == 1
    assert not g.links_into("t", "features")  # the outside link to the removed socket went too


def test_nested_groups_and_no_group_inside_itself(registry):
    g = chain(registry)
    outer_node = make_group(g, ["a", "b"])
    outer = g.groups[outer_node.type_id[6:]]
    inner_node = make_group(outer.graph, ["b"])
    flat, res = run(g, registry)
    key = f"{outer_node.id}/{inner_node.id}/b"
    assert key in flat.graph.nodes and res[key].outputs["features"] == [0, 6, 12, 18]
    # the outer group cannot be added inside itself (nor inside a group it uses)
    inner_group = g.groups[inner_node.type_id[6:]]
    assert outer_node.type_id not in {t.id for t in inner_group.graph.registry}
    assert outer_node.type_id not in {t.id for t in outer.graph.registry}
    assert inner_node.type_id in {t.id for t in g.registry}
    data = g.to_dict()
    assert Graph.from_dict(data, registry).to_dict() == data


def test_ungroup_restores_nodes_and_links(registry):
    g = chain(registry)
    _, before = run(g, registry)
    node = make_group(g, ["a", "b"])
    gid = node.type_id[6:]
    new_ids = ungroup(g, node.id)
    assert sorted(new_ids) == ["a", "b"] and gid not in g.groups
    _, after = run(g, registry)
    assert after["view"].status == Status.OK and after["b"].outputs == before["b"].outputs
    with pytest.raises(GraphError):
        ungroup(g, "src")


def test_muted_group_passes_its_input_through(registry):
    g = chain(registry)
    node = make_group(g, ["a", "b"])
    node.muted = True
    flat, res = run(g, registry)
    assert not any(k.startswith(node.id) for k in flat.graph.nodes)
    assert flat.graph.links_into("view", "features")[0].from_node == "src"


def test_flat_graph_ids_and_preview(registry):
    g = chain(registry)
    node = make_group(g, ["a"])
    flat, res = run(g, registry, RunMode.PREVIEW)
    assert res[f"{node.id}/a"].sampling_label  # sampled data flows through groups
    assert flat.graph.output_nodes() == ["view"]
