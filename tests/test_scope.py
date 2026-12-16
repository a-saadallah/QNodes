"""Run scope: only what feeds an output runs, unchanged nodes are not run twice."""

from qnodes.core import Engine, Graph, RunMode, SamplingMode, SamplingSettings, Status
from qnodes.core.graph import changed_nodes

PREVIEW = SamplingSettings(mode=SamplingMode.RANDOM, fraction=0.1, seed=1)


def build(registry):
    """src -> scale -> view, plus a dangling branch src -> total, and a spare writer."""
    g = Graph(registry)
    g.add_node("test.source", id="src")
    g.add_node("test.scale", id="scale")
    g.add_node("test.view", id="view")
    g.add_node("test.total", id="dangling")
    g.add_node("test.write", id="spare")  # an output with nothing connected
    g.connect("src", "features", "scale", "features")
    g.connect("scale", "features", "view", "features")
    g.connect("src", "features", "dangling", "features")
    return g


def test_output_nodes_are_connected_outputs(registry):
    g = build(registry)
    assert g.output_nodes() == ["view"]
    g.connect("scale", "features", "spare", "features")
    assert g.output_nodes() == ["spare", "view"]


def test_only_nodes_feeding_outputs_run(registry, counter):
    g = build(registry)
    r = Engine(registry).evaluate(g, g.output_nodes(), RunMode.AUTO, PREVIEW)
    assert set(r) == {"src", "scale", "view"}
    assert "total" not in counter.calls


def test_unchanged_viewer_not_rerun(registry, counter):
    g, eng = build(registry), Engine(registry)
    first = eng.evaluate(g, ["view"], RunMode.AUTO, PREVIEW)
    shown = {"view": first["view"].cache_key}
    again = eng.evaluate(g, ["view"], RunMode.AUTO, PREVIEW, unchanged=shown)
    assert again["view"].status == Status.CACHED
    assert counter.calls == {"source": 1, "scale": 1, "view": 1}
    # Change upstream: the viewer runs again (and only the changed part recomputes).
    g.set_value("scale", "factor", 5)
    third = eng.evaluate(g, ["view"], RunMode.AUTO, PREVIEW, unchanged=shown)
    assert third["view"].status == Status.OK
    assert counter.calls == {"source": 1, "scale": 2, "view": 2}


def test_edit_in_other_branch_reruns_nothing(registry, counter):
    g, eng = build(registry), Engine(registry)
    first = eng.evaluate(g, g.output_nodes(), RunMode.AUTO, PREVIEW)
    g.set_value("dangling", "features", None)  # touch a node that feeds no output
    g.nodes["dangling"].label = "renamed"
    eng.evaluate(g, g.output_nodes(), RunMode.AUTO, PREVIEW, unchanged={"view": first["view"].cache_key})
    assert counter.calls == {"source": 1, "scale": 1, "view": 1}


def test_failures_not_retried_live_until_inputs_change(registry, counter):
    g = Graph(registry)
    g.add_node("test.source", id="src")
    g.add_node("test.boom", id="boom")
    g.add_node("test.view", id="view")
    g.connect("src", "features", "boom", "features")
    g.connect("boom", "features", "view", "features")
    eng = Engine(registry)
    assert eng.evaluate(g, ["view"], RunMode.AUTO, PREVIEW)["boom"].status == Status.ERROR
    r = eng.evaluate(g, ["view"], RunMode.AUTO, PREVIEW)
    assert r["boom"].status == Status.ERROR and r["boom"].error == "RuntimeError: boom"
    assert counter.calls["boom"] == 1
    eng.evaluate(g, ["view"], RunMode.PREVIEW, PREVIEW)  # explicit runs retry
    assert counter.calls["boom"] == 2
    g.set_value("src", "count", 50)  # changed input: retried live too
    eng.evaluate(g, ["view"], RunMode.AUTO, PREVIEW)
    assert counter.calls["boom"] == 3


def test_full_only_outputs_wait_for_full_run(registry, counter):
    g = build(registry)
    g.connect("scale", "features", "spare", "features")
    eng = Engine(registry)
    r = eng.evaluate(g, ["spare"], RunMode.PREVIEW, PREVIEW)
    assert r["spare"].status == Status.BLOCKED and "Run full" in r["spare"].error
    assert "write" not in counter.calls
    r = eng.evaluate(g, ["spare"], RunMode.FULL)
    assert r["spare"].status == Status.OK and counter.calls["write"] == 1


def test_changed_nodes(registry):
    old = build(registry)
    new = Graph.from_dict(old.to_dict(), registry)
    new.nodes["scale"].position = (100.0, 50.0)  # moving is not a change
    new.nodes["scale"].ui["collapsed"] = True
    assert changed_nodes(old, new) == set()
    new.set_value("scale", "factor", 7)
    assert changed_nodes(old, new) == {"scale", "view"}
    new2 = Graph.from_dict(old.to_dict(), registry)
    new2.disconnect("dangling", "features")
    assert changed_nodes(old, new2) == {"dangling"}
    new2.remove_node("src")
    assert changed_nodes(old, new2) == {"src", "scale", "view", "dangling"}


def test_progress_callbacks(registry):
    g = build(registry)
    started, done = [], []
    r = Engine(registry).evaluate(
        g,
        ["view"],
        RunMode.PREVIEW,
        PREVIEW,
        on_node=lambda nid, i, n: started.append((nid, i, n)),
        on_result=lambda nid, res: done.append((nid, res.status)),
    )
    assert started == [("src", 0, 3), ("scale", 1, 3), ("view", 2, 3)]
    assert done == [(nid, r[nid].status) for nid, _, _ in started]
