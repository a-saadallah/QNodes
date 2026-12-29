"""Multi-inputs, socket compatibility and value display."""

import pytest

from qnodes.core import Engine, Graph, GraphError, NodeType, RunMode, SocketDef, SocketType, Status
from qnodes.core.sockets import can_link
from qnodes.core.values import coerce, format_value

T = SocketType


@pytest.fixture
def reg(registry, counter):
    def merge(ctx, inp):
        counter.hit("merge")
        return {"features": [f for part in inp["parts"] for f in part]}

    registry.register(
        NodeType(
            "test.merge",
            "Merge",
            "Test",
            [SocketDef("parts", T.VECTOR, meta={"multi": True})],
            [SocketDef("features", T.VECTOR)],
            merge,
        )
    )
    return registry


def test_multi_input_collects_links_in_order(reg):
    g = Graph(reg)
    a = g.add_node("test.source", values={"count": 3})
    b = g.add_node("test.source", values={"count": 2})
    m = g.add_node("test.merge")
    g.connect(b.id, "features", m.id, "parts")
    g.connect(a.id, "features", m.id, "parts")
    g.connect(a.id, "features", m.id, "parts")  # duplicate: ignored
    assert len(g.links_into(m.id, "parts")) == 2
    res = Engine(reg).evaluate(g, mode=RunMode.FULL)
    assert res[m.id].outputs["features"] == [0, 1, 0, 1, 2]


def test_multi_input_hash_follows_links(reg, counter):
    g = Graph(reg)
    a = g.add_node("test.source", values={"count": 3})
    b = g.add_node("test.source", values={"count": 2})
    m = g.add_node("test.merge")
    g.connect(a.id, "features", m.id, "parts")
    eng = Engine(reg)
    eng.evaluate(g, mode=RunMode.FULL)
    g.connect(b.id, "features", m.id, "parts")
    res = eng.evaluate(g, mode=RunMode.FULL)
    assert res[m.id].status == Status.OK and counter.calls["merge"] == 2
    g.remove_link(g.links_into(m.id, "parts")[1])
    assert eng.evaluate(g, mode=RunMode.FULL)[m.id].status == Status.CACHED


def test_empty_required_multi_input_is_missing(reg):
    g = Graph(reg)
    m = g.add_node("test.merge")
    res = Engine(reg).evaluate(g, mode=RunMode.FULL)
    assert res[m.id].status == Status.ERROR and "parts" in res[m.id].error.lower()


def test_single_input_replaces_link(reg):
    g = Graph(reg)
    a = g.add_node("test.source")
    b = g.add_node("test.source")
    s = g.add_node("test.scale")
    g.connect(a.id, "features", s.id, "features")
    g.connect(b.id, "features", s.id, "features")
    assert [lnk.from_node for lnk in g.links_into(s.id, "features")] == [b.id]


def test_layer_connects_to_extent_and_crs_and_accepts_meta():
    layer = SocketDef("l", T.VECTOR)
    assert can_link(layer, SocketDef("e", T.EXTENT))
    assert can_link(SocketDef("r", T.RASTER), SocketDef("c", T.CRS))
    assert not can_link(SocketDef("s", T.STRING), SocketDef("n", T.NUMBER))
    dynamic = SocketDef("n", T.NUMBER, meta={"accepts": ["field", "string"]})
    assert can_link(SocketDef("s", T.STRING), dynamic)
    assert not can_link(layer, SocketDef("x", T.ANY, meta={"no_socket": True}))


def test_graph_rejects_incompatible(reg):
    g = Graph(reg)
    a = g.add_node("test.total")
    s = g.add_node("test.scale")
    g.connect(a.id, "value", s.id, "factor")  # number -> number
    with pytest.raises(GraphError):
        g.connect(a.id, "value", s.id, "features")


def test_value_summaries():
    enum = SocketDef("e", T.INTEGER, meta={"choices": ["Sum", "Mean", "Max"], "multiple": True})
    assert format_value(enum, [0, 2]) == "Sum, Max"
    prop = {"$qgis": "property", "expression": '"height" * 2'}
    assert format_value(SocketDef("d", T.NUMBER), prop) == 'ƒ "height" * 2'
    assert format_value(SocketDef("m", T.ANY), [{"a": 1}, {"b": 2}]) == "2 items"
    assert format_value(SocketDef("f", T.STRING), ["name", "id"]) == "name, id"


def test_coerce_multiple():
    fields = SocketDef("f", T.STRING, meta={"multiple": True})
    assert coerce(fields, "name, id ,") == ["name", "id"]
    bands = SocketDef("b", T.INTEGER, meta={"multiple": True, "widget": "band"})
    assert coerce(bands, "1, 3") == [1, 3]
