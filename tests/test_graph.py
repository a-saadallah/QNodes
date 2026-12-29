import pytest

from qnodes.core import Graph, GraphError, SocketType, can_connect


def chain(registry):
    g = Graph(registry)
    src = g.add_node("test.source", id="src")
    sc = g.add_node("test.scale", id="scale")
    tot = g.add_node("test.total", id="total")
    g.connect("src", "features", "scale", "features")
    g.connect("scale", "features", "total", "features")
    return g, src, sc, tot


def test_defaults_filled(registry):
    g = Graph(registry)
    n = g.add_node("test.scale")
    assert n.values["factor"] == 2


def test_type_check(registry):
    g = Graph(registry)
    g.add_node("test.total", id="t")
    g.add_node("test.scale", id="s")
    with pytest.raises(GraphError):
        g.connect("t", "value", "s", "features")  # number -> vector
    g.connect("t", "value", "s", "factor")  # number -> number is fine


def test_implicit_conversions():
    assert can_connect(SocketType.INTEGER, SocketType.NUMBER)
    assert can_connect(SocketType.NUMBER, SocketType.FIELD)
    assert not can_connect(SocketType.NUMBER, SocketType.INTEGER)
    assert not can_connect(SocketType.RASTER, SocketType.VECTOR)


def test_cycle_rejected(registry):
    g, *_ = chain(registry)
    g.add_node("test.scale", id="s2")
    g.connect("scale", "features", "s2", "features")
    with pytest.raises(GraphError):
        g.connect("s2", "features", "scale", "features")


def test_input_accepts_one_link(registry):
    g, *_ = chain(registry)
    g.add_node("test.source", id="src2")
    g.connect("src2", "features", "scale", "features")
    assert [lnk.from_node for lnk in g.incoming("scale")] == ["src2"]


def test_topological_order_and_targets(registry):
    g, *_ = chain(registry)
    g.add_node("test.source", id="other")
    assert g.topological_order(["total"]) == ["src", "scale", "total"]
    assert "other" in g.topological_order()


def test_remove_node_drops_links(registry):
    g, *_ = chain(registry)
    g.remove_node("scale")
    assert g.links == []


def test_roundtrip(registry):
    g, *_ = chain(registry)
    g.set_value("scale", "factor", 5)
    g.meta["title"] = "demo"
    g2 = Graph.from_dict(g.to_dict(), registry)
    assert g2.to_dict() == g.to_dict()


def test_unknown_types_kept_unless_strict(registry):
    data = {
        "format": "qnodes-graph",
        "version": 1,
        "nodes": [{"id": "x", "type": "pack.not_installed"}],
        "links": [],
    }
    g = Graph.from_dict(data, registry)
    assert g.missing_types() == {"pack.not_installed"}
    with pytest.raises(GraphError):
        Graph.from_dict(data, registry, strict=True)


def test_newer_format_rejected(registry):
    with pytest.raises(GraphError):
        Graph.from_dict({"format": "qnodes-graph", "version": 999}, registry)


def test_damaged_and_newer_files_raise_graph_error(registry):
    """Bad graph files give a GraphError (a ValueError), never a KeyError or TypeError from deep
    inside, so the editor can show a clear message."""
    import pytest

    from qnodes.core.graph import GraphError

    assert issubclass(GraphError, ValueError)
    node = {"id": "a", "type": "test.source", "values": {}, "position": [0, 0]}
    bad = {
        "not a dict": [],
        "no format": {"nodes": []},
        "bad version": {"format": "qnodes-graph", "version": "x"},
        "nodes not a list": {"format": "qnodes-graph", "version": 1, "nodes": "x"},
        "node without id": {"format": "qnodes-graph", "version": 1, "nodes": [{"type": "test.source"}]},
        "link junk": {"format": "qnodes-graph", "version": 1, "nodes": [node], "links": [{"from": "a"}]},
        "frames junk": {"format": "qnodes-graph", "version": 1, "nodes": [], "frames": [7]},
    }
    for name, data in bad.items():
        with pytest.raises(GraphError):
            Graph.from_dict(data, registry)
        assert name
    with pytest.raises(GraphError, match="newer QNodes"):
        Graph.from_dict({"format": "qnodes-graph", "version": 99, "nodes": []}, registry)


def test_broken_position_falls_back_to_origin(registry):
    for pos in ("x", None, [1], [1, "a"], 5):
        node = {"id": "a", "type": "test.source", "values": {}, "position": pos}
        data = {"format": "qnodes-graph", "version": 1, "nodes": [node], "links": []}
        assert Graph.from_dict(data, registry).nodes["a"].position == (0.0, 0.0)
