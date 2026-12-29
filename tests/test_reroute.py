"""Reroute points: dots on links. Runs link around them, so results and caching are unchanged."""

from qnodes.core import Engine, Graph, RunMode
from qnodes.core.nodegroups import REROUTE, flatten, make_group, reroute_def, reroute_source
from qnodes.core.sampling import SamplingSettings


def run(graph, registry):
    flat = flatten(graph)
    return flat, Engine(registry).evaluate(flat.graph, None, RunMode.FULL, SamplingSettings())


def routed(registry) -> Graph:
    """src -> r1 -> r2 -> a (scale) -> total, with a second branch r1 -> b."""
    g = Graph(registry)
    g.add_node("test.source", id="src", values={"count": 4})
    g.add_node(REROUTE, id="r1")
    g.add_node(REROUTE, id="r2")
    g.add_node("test.scale", id="a", values={"factor": 2})
    g.add_node("test.scale", id="b", values={"factor": 3})
    g.add_node("test.total", id="t")
    g.connect("src", "features", "r1", "input")
    g.connect("r1", "output", "r2", "input")
    g.connect("r2", "output", "a", "features")
    g.connect("r1", "output", "b", "features")
    g.connect("a", "features", "t", "features")
    return g


def test_reroutes_pass_through_and_never_run(registry, counter):
    g = routed(registry)
    flat, results = run(g, registry)
    assert REROUTE not in {n.type_id for n in flat.graph.nodes.values()}
    assert {(lnk.from_node, lnk.to_node) for lnk in flat.graph.links} == {
        ("src", "a"),
        ("src", "b"),
        ("a", "t"),
    }
    assert results["t"].outputs == {"value": 12} and results["b"].outputs == {"features": [0, 3, 6, 9]}
    assert flat.source("r2", "output") == ("src", "features")
    assert counter.calls["source"] == 1


def test_types_and_sources_through_reroutes(registry):
    g = routed(registry)
    assert reroute_source(g, "r2", "output") == ("src", "features")
    assert reroute_def(g, "r2").type.value == "vector"
    g.disconnect("r1", "input")
    assert reroute_source(g, "r2", "output") is None and reroute_def(g, "r2") is None
    _, results = run(g, registry)  # nothing arrives: the target misses its input, as if unlinked
    assert "a" in results and results["a"].outputs != {"features": [0, 2, 4, 6]}


def test_same_cache_with_or_without_reroutes(registry, counter):
    plain = Graph(registry)
    plain.add_node("test.source", id="src", values={"count": 4})
    plain.add_node("test.scale", id="a", values={"factor": 2})
    plain.connect("src", "features", "a", "features")
    engine = Engine(registry)
    engine.evaluate(flatten(plain).graph, None, RunMode.FULL, SamplingSettings())
    g = Graph.from_dict(plain.to_dict(), registry)
    g.disconnect("a", "features")
    g.add_node(REROUTE, id="r")
    g.connect("src", "features", "r", "input")
    g.connect("r", "output", "a", "features")
    results = engine.evaluate(flatten(g).graph, None, RunMode.FULL, SamplingSettings())
    assert results["a"].status.value == "cached" and counter.calls["scale"] == 1


def test_reroutes_inside_groups_and_saved(registry):
    g = routed(registry)
    node = make_group(g, ["r2", "a"])
    flat, results = run(g, registry)
    assert results["t"].outputs == {"value": 12}
    back = Graph.from_dict(g.to_dict(), registry)
    assert run(back, registry)[1]["t"].outputs == {"value": 12}
    inner = g.groups[node.type_id.split(":", 1)[1]].graph
    assert REROUTE in {n.type_id for n in inner.nodes.values()}
