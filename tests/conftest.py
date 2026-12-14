import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins"))

from qnodes.core import NodeRegistry, NodeType, RunPolicy, SocketDef, SocketType  # noqa: E402


class Counter:
    def __init__(self):
        self.calls = {}

    def hit(self, name):
        self.calls[name] = self.calls.get(name, 0) + 1


@pytest.fixture
def counter():
    return Counter()


@pytest.fixture
def registry(counter):
    """A few toy node types that work on lists of numbers ("features")."""
    reg = NodeRegistry()
    N, NUM, V = SocketType.NUMBER, SocketType.NUMBER, SocketType.VECTOR

    def source(ctx, inp):
        counter.hit("source")
        data = list(range(int(inp["count"])))
        if not ctx.sampling.is_full:
            from qnodes.core.sampling import keep_feature

            data = [f for f in data if keep_feature(f, ctx.sampling.fraction, ctx.sampling.seed)]
        return {"features": data}

    def scale(ctx, inp):
        counter.hit("scale")
        return {"features": [f * inp["factor"] for f in inp["features"]]}

    def total(ctx, inp):
        counter.hit("total")
        return {"value": sum(inp["features"])}

    def heavy(ctx, inp):
        counter.hit("heavy")
        return {"features": inp["features"]}

    def boom(ctx, inp):
        raise RuntimeError("boom")

    reg.register(
        NodeType(
            "test.source",
            "Source",
            "Test",
            [SocketDef("count", SocketType.INTEGER, default=100)],
            [SocketDef("features", V)],
            source,
            is_source=True,
        )
    )
    reg.register(
        NodeType(
            "test.scale",
            "Scale",
            "Test",
            [SocketDef("features", V), SocketDef("factor", NUM, default=2)],
            [SocketDef("features", V)],
            scale,
        )
    )
    reg.register(
        NodeType("test.total", "Total", "Test", [SocketDef("features", V)], [SocketDef("value", N)], total)
    )
    reg.register(
        NodeType(
            "test.heavy",
            "Heavy",
            "Test",
            [SocketDef("features", V)],
            [SocketDef("features", V)],
            heavy,
            default_policy=RunPolicy.MANUAL,
        )
    )
    reg.register(
        NodeType("test.boom", "Boom", "Test", [SocketDef("features", V)], [SocketDef("features", V)], boom)
    )
    return reg
