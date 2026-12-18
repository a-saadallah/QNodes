"""Frames and comments: saved with the graph (also inside groups), never run."""

from qnodes.core import Engine, Graph, RunMode
from qnodes.core.graph import COMMENT, FRAME, Frame, changed_nodes
from qnodes.core.nodegroups import flatten, make_group
from qnodes.core.sampling import SamplingSettings


def chain(registry) -> Graph:
    g = Graph(registry)
    g.add_node("test.source", id="src", values={"count": 4})
    g.add_node("test.scale", id="a", values={"factor": 2})
    g.connect("src", "features", "a", "features")
    return g


def test_round_trip(registry):
    g = chain(registry)
    g.frames["f"] = Frame(FRAME, id="f", rect=(-10, -40, 400, 200), title="Inputs", color="blue")
    g.frames["c"] = Frame(COMMENT, id="c", rect=(0, 300, 220, 40), text="Check the CRS\nfirst")
    data = g.to_dict()
    assert data["frames"][0] == {
        "id": "f",
        "kind": "frame",
        "rect": [-10, -40, 400, 200],
        "title": "Inputs",
        "color": "blue",
    }
    back = Graph.from_dict(data, registry)
    assert back.frames["f"] == g.frames["f"] and back.frames["c"].text == "Check the CRS\nfirst"
    assert back.frames["c"].kind == COMMENT and back.frames["c"].color == ""


def test_old_graphs_and_odd_data(registry):
    data = chain(registry).to_dict()
    assert "frames" not in data  # no frames: same file as before
    assert Graph.from_dict(data, registry).frames == {}
    data["frames"] = [{"kind": "something", "rect": [1, 2]}]
    frame = next(iter(Graph.from_dict(data, registry).frames.values()))
    assert frame.kind == FRAME and frame.rect == (1.0, 2.0, 0.0, 0.0) and frame.id


def test_frames_inside_groups_are_kept(registry):
    g = chain(registry)
    node = make_group(g, ["a"])
    inner = g.groups[node.type_id.split(":", 1)[1]].graph
    inner.frames["n"] = Frame(COMMENT, id="n", text="inside")
    back = Graph.from_dict(g.to_dict(), registry)
    assert back.groups[node.type_id.split(":", 1)[1]].graph.frames["n"].text == "inside"


def test_frames_change_no_result(registry):
    g = chain(registry)
    before = Graph.from_dict(g.to_dict(), registry)
    g.frames["f"] = Frame(FRAME, id="f", title="x")
    assert changed_nodes(before, g) == set()
    flat = flatten(g)
    results = Engine(registry).evaluate(flat.graph, None, RunMode.FULL, SamplingSettings())
    assert results["a"].outputs == {"features": [0, 2, 4, 6]}
