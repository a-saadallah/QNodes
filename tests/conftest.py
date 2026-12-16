import importlib.util
import sys
from pathlib import Path

import pytest

# The repository root is the plugin folder. Import it as package "qnodes" whatever the
# checkout folder is called (CI clones into "QNodes", case-sensitive on Linux).
ROOT = Path(__file__).resolve().parents[1]
if "qnodes" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "qnodes", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    sys.modules["qnodes"] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sys.modules["qnodes"])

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
        counter.hit("boom")
        raise RuntimeError("boom")

    def view(ctx, inp):
        counter.hit("view")
        return {}

    def write(ctx, inp):
        counter.hit("write")
        return {}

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
    reg.register(
        NodeType(
            "test.view", "View", "Output", [SocketDef("features", V)], [], view, cache=False, is_output=True
        )
    )
    reg.register(
        NodeType(
            "test.write",
            "Write",
            "Output",
            [SocketDef("features", V)],
            [SocketDef("path", SocketType.STRING)],
            write,
            is_output=True,
            full_only=True,
        )
    )
    return reg
