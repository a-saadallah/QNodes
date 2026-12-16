from qnodes.core import Graph
from qnodes.core.workspace import next_default_name, pack, unique_name, unpack


def test_unique_name():
    assert unique_name("Roads", []) == "Roads"
    assert unique_name("Roads", ["roads"]) == "Roads 2"
    assert unique_name("Roads 2", ["Roads", "Roads 2"]) == "Roads 3"
    assert unique_name("  a   b ", []) == "a b"
    assert unique_name("", []) == "Graph"


def test_next_default_name():
    assert next_default_name([]) == "Graph 1"
    assert next_default_name(["Graph 1", "Graph 3"]) == "Graph 2"


def test_round_trip(registry):
    g = Graph(registry)
    g.add_node("test.source", id="src")
    data = pack(
        [{"id": "a", "name": "One", "graph": g.to_dict()}, {"id": "b", "name": "Two", "graph": g.to_dict()}],
        1,
    )
    entries, active = unpack(data)
    assert [e["name"] for e in entries] == ["One", "Two"] and active == 1
    assert Graph.from_dict(entries[0]["graph"], registry).nodes["src"].type_id == "test.source"


def test_old_single_graph_projects(registry):
    g = Graph(registry)
    g.meta["name"] = "Legacy"
    entries, active = unpack(g.to_dict())
    assert len(entries) == 1 and entries[0]["name"] == "Legacy" and active == 0
    entries, _ = unpack(Graph(registry).to_dict())
    assert entries[0]["name"] == "Graph 1"


def test_repairs_bad_data(registry):
    g = Graph(registry).to_dict()
    data = {
        "format": "qnodes-workspace",
        "active": 9,
        "graphs": [
            {"id": "x", "name": "A", "graph": g},
            {"id": "x", "name": "a", "graph": g},
            {"name": "broken"},
        ],
    }
    entries, active = unpack(data)
    assert [e["name"] for e in entries] == ["A", "a 2"]
    assert len({e["id"] for e in entries}) == 2 and active == 0
    assert unpack("nonsense") == ([], 0) and unpack({"format": "other"}) == ([], 0)
