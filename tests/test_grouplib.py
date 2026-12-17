"""Group library: save groups as files, offer them in every graph, rename sockets, clean up."""

import json

import pytest

from qnodes.core import Graph, grouplib
from qnodes.core.grouplib import Library
from qnodes.core.nodegroups import make_group, remove_unused_groups, rename_socket, unused_groups


@pytest.fixture
def library(tmp_path):
    mine, team = tmp_path / "mine", tmp_path / "team"
    lib = Library([("My library", str(mine)), ("Team library", str(team))])
    old = grouplib.current()
    grouplib.set_library(lib)
    yield lib, str(mine), str(team)
    grouplib.set_library(old)


def grouped(registry):
    g = Graph(registry)
    g.add_node("test.source", id="src", values={"count": 3})
    g.add_node("test.scale", id="a", values={"factor": 4})
    g.add_node("test.view", id="v")
    g.connect("src", "features", "a", "features")
    g.connect("a", "features", "v", "features")
    node = make_group(g, ["a"], name="Times four")
    return g, node


def test_save_and_use_in_another_graph(registry, library):
    lib, mine, _ = library
    g, node = grouped(registry)
    gid = node.type_id[6:]
    path = lib.save(g, gid, mine)
    assert path.endswith("Times four.qngroup") and json.load(open(path))["format"] == "qnodes-group"
    (entry,) = lib.entries()
    assert entry.name == "Times four" and entry.source == "My library" and entry.node_count == 1
    other = Graph(registry)
    offered = {t.id: t for t in other.registry}
    assert entry.type_id in offered and offered[entry.type_id].category == "Group / Library"
    assert [s.type.value for s in offered[entry.type_id].inputs] == ["vector"]
    added = other.add_node(entry.type_id)  # copies the group into the graph
    assert added.type_id == node.type_id and gid in other.groups
    assert entry.type_id not in {t.id for t in other.registry}  # now listed as the graph's own group
    assert Graph.from_dict(other.to_dict(), registry).groups[gid].name == "Times four"


def test_nested_groups_come_along_and_save_replaces(registry, library):
    lib, mine, team = library
    g, node = grouped(registry)
    gid = node.type_id[6:]
    inner = g.groups[gid].graph
    nested = make_group(inner, ["a"], name="Inner")
    lib.save(g, gid, team)
    entry = lib.get(gid)
    assert entry.uses() == {nested.type_id[6:]} and entry.source == "Team library"
    other = Graph(registry)
    other.add_node(entry.type_id)
    assert set(other.groups) == {gid, nested.type_id[6:]}
    # saving again replaces the file of this group; a rename moves the file
    g.groups[gid].name = "Times four v2"
    path = lib.save(g, gid, team)
    assert path.endswith("Times four v2.qngroup") and len(lib.entries()) == 1
    # another group with a taken file name needs overwrite
    g2, node2 = grouped(registry)
    g2.groups[node2.type_id[6:]].name = "Times four v2"
    with pytest.raises(FileExistsError):
        lib.save(g2, node2.type_id[6:], team)


def test_bad_files_are_reported_not_fatal(registry, library, tmp_path):
    lib, mine, _ = library
    import os

    os.makedirs(mine)
    with open(os.path.join(mine, "broken.qngroup"), "w") as f:
        f.write("{nope")
    assert lib.entries() == [] and "broken.qngroup" in lib.errors[0]


def test_rename_socket_keeps_links(registry):
    g, node = grouped(registry)
    group = g.groups[node.type_id[6:]]
    name = group.inputs[0].name
    assert rename_socket(group, "inputs", name, "Points")
    assert group.inputs[0].label == "Points" and group.inputs[0].name == name
    assert g.links_into(node.id, name)  # still linked
    assert not rename_socket(group, "inputs", name, "  ")
    data = g.to_dict()
    assert Graph.from_dict(data, registry).groups[group.id].inputs[0].label == "Points"


def test_unused_groups(registry):
    g, node = grouped(registry)
    gid = node.type_id[6:]
    assert unused_groups(g) == []
    g.remove_node(node.id)
    assert unused_groups(g) == [gid]
    assert remove_unused_groups(g) == [gid] and not g.groups
