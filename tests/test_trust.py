"""Trust: which nodes of a graph from elsewhere must be confirmed before they run."""

from types import SimpleNamespace

from qnodes.core import Graph
from qnodes.core.registry import NodeType
from qnodes.core.sockets import SocketDef, SocketType
from qnodes.core.trust import MAX_REMEMBERED, fingerprint, node_risk, remember, risks


def _register(registry, type_id, label):
    registry.register(NodeType(type_id, label, "Test", [SocketDef("x", SocketType.ANY)], [], lambda c, i: {}))


def test_rules_name_what_happens():
    tools = {"cc.sor": SimpleNamespace(label="Outlier removal")}
    assert "Outlier removal" in node_risk("cc.sor", {}, tools)
    assert (
        node_risk("qnodes.export", {"path": "C:/data/roads.gpkg"}, {}) == "writes a file: C:/data/roads.gpkg"
    )
    assert node_risk("qnodes.export", {"settings": {"path": "/x/a.tif"}}, {}).endswith("/x/a.tif")
    assert node_risk("qnodes.export", {}, {}) == ""  # no path: it cannot write anything
    assert "deletes all features" in node_risk("native:truncatetable", {}, {})
    assert "example.org" in node_risk("native:filedownloader", {"URL": "https://example.org/x"}, {})
    assert "DROP TABLE" in node_risk("native:postgisexecutesql", {"SQL": "DROP TABLE roads"}, {})
    assert "import os" in node_risk("qgis:advancedpythonfieldcalculator", {"FORMULA": "import os"}, {})
    assert node_risk("script:myscript", {}, {}) and node_risk("model:mymodel", {}, {})
    assert node_risk("native:setprojectvariable", {}, {})
    # everyday tools work on copies and temporary files
    for safe in (
        "native:buffer",
        "native:executesql",
        "qgis:executesql",
        "native:setlayerstyle",
        "qnodes.viewer",
    ):
        assert node_risk(safe, {"SQL": "select 1"}, {}) == "", safe


def test_only_nodes_in_scope_and_not_muted(registry):
    _register(registry, "native:truncatetable", "Truncate table")
    _register(registry, "qnodes.export", "Export")
    g = Graph(registry)
    g.add_node("native:truncatetable", id="t", label="Empty it")
    g.add_node("qnodes.export", id="e", values={"path": "/tmp/o.gpkg"})
    found = risks(g, registry)
    assert [(r.node_id, r.node_name) for r in found] == [("t", "Empty it"), ("e", "Export")]
    assert [r.node_id for r in risks(g, registry, ["e"])] == ["e"]
    g.nodes["t"].muted = True
    assert [r.node_id for r in risks(g, registry)] == ["e"]


def test_fingerprint_changes_with_the_risky_nodes_only(registry):
    _register(registry, "qnodes.export", "Export")
    g = Graph(registry)
    g.add_node("qnodes.export", id="e", values={"path": "/tmp/o.gpkg"})
    g.add_node("test.source", id="s")
    first = fingerprint(g, risks(g, registry))
    g.nodes["s"].position = (100.0, 5.0)
    g.add_node("test.source", id="s2")
    assert fingerprint(g, risks(g, registry)) == first  # other edits keep the trust
    g.nodes["e"].values["path"] = "/home/me/important.gpkg"
    assert fingerprint(g, risks(g, registry)) != first


def test_remember_keeps_the_newest():
    prints = [str(i) for i in range(MAX_REMEMBERED)]
    out = remember(prints, "new")
    assert len(out) == MAX_REMEMBERED and out[-1] == "new" and "0" not in out
    assert remember(["a", "b"], "a") == ["b", "a"]
