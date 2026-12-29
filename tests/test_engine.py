from qnodes.core import Engine, Graph, RunMode, SamplingMode, SamplingSettings, Status


def build(registry):
    g = Graph(registry)
    g.add_node("test.source", id="src")
    g.add_node("test.scale", id="scale")
    g.add_node("test.total", id="total")
    g.connect("src", "features", "scale", "features")
    g.connect("scale", "features", "total", "features")
    return g


PREVIEW = SamplingSettings(mode=SamplingMode.RANDOM, fraction=0.1, seed=1)


def test_full_run(registry):
    r = Engine(registry).evaluate(build(registry), mode=RunMode.FULL)
    assert r["total"].status == Status.OK
    assert r["total"].outputs["value"] == 2 * sum(range(100))


def test_cache_only_reruns_changed_part(registry, counter):
    g, eng = build(registry), Engine(registry)
    eng.evaluate(g, mode=RunMode.FULL)
    g.set_value("scale", "factor", 3)
    r = eng.evaluate(g, mode=RunMode.FULL)
    assert r["src"].status == Status.CACHED
    assert r["scale"].status == Status.OK
    assert counter.calls == {"source": 1, "scale": 2, "total": 2}


def test_preview_and_full_cached_separately(registry):
    g, eng = build(registry), Engine(registry)
    preview = eng.evaluate(g, mode=RunMode.PREVIEW, sampling=PREVIEW)
    full = eng.evaluate(g, mode=RunMode.FULL, sampling=PREVIEW)  # FULL ignores sampling
    assert preview["total"].outputs["value"] < full["total"].outputs["value"]
    assert preview["total"].sampling_label == "PREVIEW 10%"
    assert full["total"].sampling_label == ""
    again = eng.evaluate(g, mode=RunMode.PREVIEW, sampling=PREVIEW)
    assert again["total"].status == Status.CACHED
    assert again["total"].outputs == preview["total"].outputs


def test_auto_stops_at_manual_nodes(registry, counter):
    g = build(registry)
    g.add_node("test.heavy", id="heavy")
    g.add_node("test.total", id="t2")
    g.connect("src", "features", "heavy", "features")
    g.connect("heavy", "features", "t2", "features")
    eng = Engine(registry)
    r = eng.evaluate(g, mode=RunMode.AUTO, sampling=PREVIEW)
    assert r["heavy"].status == Status.BLOCKED
    assert r["t2"].status == Status.SKIPPED
    assert r["total"].status == Status.OK  # other branch still updates
    r = eng.evaluate(g, mode=RunMode.PREVIEW, sampling=PREVIEW)
    assert r["heavy"].status == Status.OK
    # Once computed, AUTO uses the cached result of the manual node.
    r = eng.evaluate(g, mode=RunMode.AUTO, sampling=PREVIEW)
    assert r["heavy"].status == Status.CACHED and r["t2"].status == Status.CACHED


def test_errors_are_contained(registry):
    g = build(registry)
    g.add_node("test.boom", id="boom")
    g.add_node("test.total", id="t2")
    g.connect("src", "features", "boom", "features")
    g.connect("boom", "features", "t2", "features")
    r = Engine(registry).evaluate(g, mode=RunMode.FULL)
    assert r["boom"].status == Status.ERROR and "boom" in r["boom"].error
    assert r["t2"].status == Status.SKIPPED
    assert r["total"].status == Status.OK


def test_missing_required_input(registry):
    g = Graph(registry)
    g.add_node("test.total", id="t")
    r = Engine(registry).evaluate(g, mode=RunMode.FULL)
    assert r["t"].status == Status.ERROR


def test_muted_node_passes_through(registry):
    g = build(registry)
    g.nodes["scale"].muted = True
    r = Engine(registry).evaluate(g, mode=RunMode.FULL)
    assert r["total"].outputs["value"] == sum(range(100))


def test_unknown_node_type(registry):
    data = build(registry).to_dict()
    data["nodes"][0]["type"] = "gone.node"
    g = Graph.from_dict(data, registry)
    r = Engine(registry).evaluate(g, mode=RunMode.FULL)
    assert r["src"].status == Status.UNAVAILABLE
    assert r["total"].status == Status.SKIPPED


def test_cancel(registry):
    class FB:
        def isCanceled(self):
            return True

        def pushInfo(self, m):
            pass

    r = Engine(registry).evaluate(build(registry), mode=RunMode.FULL, feedback=FB())
    assert all(x.status == Status.CANCELED for x in r.values())


def test_uncached_node_always_recomputes(registry, counter):
    registry.get("test.total").cache = False
    g, eng = build(registry), Engine(registry)
    eng.evaluate(g, mode=RunMode.FULL)
    r = eng.evaluate(g, mode=RunMode.FULL)
    assert r["total"].status == Status.OK
    assert counter.calls["total"] == 2 and counter.calls["source"] == 1


def test_input_hook_and_resources(registry):
    seen = []
    registry.get("test.total").compute = lambda ctx, inp: {"value": ctx.resources["k"] + len(inp["features"])}
    r = Engine(registry).evaluate(
        build(registry), mode=RunMode.FULL, resources={"k": 1000}, input_hook=lambda v: seen.append(v) or v
    )
    assert r["total"].outputs["value"] == 1100
    assert len(seen) == 2  # one per link


def test_nodes_that_make_data_are_sampled_in_previews(registry):
    """A node without inputs that makes a layer (random points) is sampled like a layer input;
    the preview tag shows only on data that really comes from a sample."""
    from qnodes.core import NodeType, SocketDef, SocketType

    registry.register(
        NodeType(
            "test.make",
            "Make",
            "Test",
            [SocketDef("count", SocketType.INTEGER, default=200)],
            [SocketDef("features", SocketType.VECTOR)],
            lambda ctx, inp: {"features": list(range(inp["count"]))},
        )
    )
    registry.register(
        NodeType(
            "test.number",
            "Number",
            "Test",
            [],
            [SocketDef("value", SocketType.NUMBER)],
            lambda c, i: {"value": 1},
        )
    )
    seen = []

    def sampler(ctx, node_type, outputs):
        seen.append(node_type.id)
        return {"features": outputs["features"][: ctx.sampling.first_n]}

    first10 = SamplingSettings(mode=SamplingMode.FIRST_N, first_n=10)
    g = Graph(registry)
    g.add_node("test.make", id="make")
    g.add_node("test.total", id="total")
    g.add_node("test.number", id="num")
    g.connect("make", "features", "total", "features")
    eng = Engine(registry)

    r = eng.evaluate(g, mode=RunMode.PREVIEW, sampling=first10)  # no sampler: data stays whole
    assert len(r["make"].outputs["features"]) == 200 and r["make"].sampling_label == ""

    registry.output_sampler = sampler
    r = Engine(registry).evaluate(g, mode=RunMode.PREVIEW, sampling=first10)
    assert len(r["make"].outputs["features"]) == 10 and seen == ["test.make"]
    assert r["make"].sampling_label == r["total"].sampling_label == "PREVIEW first 10"
    assert r["num"].sampling_label == ""  # nothing sampled there
    full = Engine(registry).evaluate(g, mode=RunMode.FULL)
    assert len(full["make"].outputs["features"]) == 200 and seen == ["test.make"]


def test_source_state_is_part_of_the_cache_key(registry, counter):
    """A layer input reads data from outside the graph: when that data changes (edits, filter,
    file), the host gives a new source state and the node runs again; unchanged, it is cached."""
    from qnodes.core.engine import SOURCE_STATE_KEY

    g, eng = build(registry), Engine(registry)

    def run(state):
        return eng.evaluate(g, mode=RunMode.FULL, resources={SOURCE_STATE_KEY: {"src": state}})

    run(["layer", 1])
    assert run(["layer", 1])["src"].status == Status.CACHED
    r = run(["layer", 2])  # the layer's data changed
    assert r["src"].status == Status.OK and r["total"].status == Status.OK
    assert counter.calls["source"] == 2
