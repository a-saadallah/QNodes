"""Python nodes: functions decorated with @node in .py files become node types."""

import textwrap

import pytest

from qnodes.core import Engine, Graph, RunMode, builtin_nodes, pynodes, trust
from qnodes.core.engine import Status
from qnodes.core.sampling import SamplingSettings
from qnodes.core.sockets import SocketType
from qnodes.sdk import NUMBER, Input, Output, SDKError, node

HEADER = "from qnodes.sdk import ANY, INTEGER, NUMBER, STRING, VECTOR, Input, Output, node\n"


def write(folder, name, body):
    path = folder / name
    path.write_text(HEADER + textwrap.dedent(body), encoding="utf-8")
    return path


@pytest.fixture
def reg(registry):
    builtin_nodes.register(registry)
    return registry


def load(registry, *folders):
    found, errors = pynodes.load_folders(list(folders))
    pynodes.install(registry, found, errors)
    return errors


def run(registry, graph, target):
    results = Engine(registry).evaluate(graph, [target], RunMode.FULL, SamplingSettings())
    return results


def test_declare_and_run(tmp_path, reg):
    write(
        tmp_path,
        "math_nodes.py",
        '''
        @node(
            "t.scale",
            category="Test",
            inputs=[
                Input("x", NUMBER, default=2.0, min=0),
                Input("how", STRING, choices=["double", "triple"]),
            ],
            outputs=[Output("y", NUMBER)],
        )
        def scale_it(ctx, x, how):
            """Multiplies."""
            ctx.log("scaling")
            return x * (2 if how == "double" else 3)

        @node("t.split", outputs=[Output("a", NUMBER), Output("b", NUMBER)], inputs=[Input("x", NUMBER)])
        def split(ctx, x):
            return x - 1, x + 1

        @node("t.named", outputs=[Output("a", NUMBER), Output("b", NUMBER)])
        def named(ctx):
            return {"b": 5, "a": 4}
        ''',
    )
    assert load(reg, tmp_path) == []
    t = reg.get("t.scale")
    assert t.label == "Scale it" and t.category == "Test" and t.description == "Multiplies."
    x = t.input("x")
    assert x.type == SocketType.NUMBER and x.default == 2.0 and x.meta["min"] == 0
    assert t.input("how").meta["choices"] == ["double", "triple"] and t.input("how").default == "double"
    assert reg.python_nodes["t.scale"].endswith("math_nodes.py")

    g = Graph(reg)
    g.add_node("t.scale", id="s", values={"x": 5.0, "how": "triple"})
    g.add_node("t.split", id="p")
    g.add_node("t.named", id="n")
    g.connect("s", "y", "p", "x")
    results = run(reg, g, "p")
    assert results["s"].outputs == {"y": 15.0}
    assert results["p"].outputs == {"a": 14.0, "b": 16.0}
    assert run(reg, g, "n")["n"].outputs == {"a": 4, "b": 5}


def test_errors_name_file_and_line(tmp_path, reg):
    write(tmp_path, "a_good.py", '@node("t.ok", outputs=[Output("v", NUMBER)])\ndef ok(ctx):\n    return 1\n')
    write(tmp_path, "b_syntax.py", "def broken(:\n")
    write(tmp_path, "c_raises.py", "x = 1\nraise RuntimeError('boom')\n")
    write(tmp_path, "d_args.py", '@node("t.args", inputs=[Input("size", NUMBER)])\ndef f(ctx):\n    pass\n')
    write(tmp_path, "e_type.py", '@node("t.type", inputs=[Input("x", "colour")])\ndef f(ctx, x):\n    pass\n')
    write(
        tmp_path,
        "g_same.py",
        '@node("t.same", inputs=[Input("a", NUMBER)], outputs=[Output("a", NUMBER)])\n'
        "def f(ctx, a):\n    return a\n",
    )
    write(
        tmp_path,
        "h_twice.py",
        '@node("t.twice", inputs=[Input("a", NUMBER), Input("a", NUMBER)])\ndef f(ctx, a):\n    pass\n',
    )
    write(tmp_path, "f_dupe.py", '@node("t.ok")\ndef again(ctx):\n    pass\n')
    write(tmp_path, "_helper.py", "raise RuntimeError('never loaded')\n")
    errors = load(reg, tmp_path)
    text = "\n".join(errors)
    assert "b_syntax.py, line 2: SyntaxError" in text  # line 1 is the import header
    assert "c_raises.py, line 3: RuntimeError: boom" in text
    assert "d_args.py" in text and "no argument for input(s) size" in text
    assert "e_type.py" in text and "unknown type 'colour'" in text
    assert "f_dupe.py: node id 't.ok' is already used in a_good.py" in text
    assert "_helper" not in text
    assert "h_twice.py" in text and "two inputs named 'a'" in text
    assert "t.ok" in reg and "t.same" in reg and "t.args" not in reg and len(errors) == 6


def test_runtime_errors_and_wrong_returns(tmp_path, reg):
    write(
        tmp_path,
        "n.py",
        """
        @node("t.fail", outputs=[Output("v", NUMBER)])
        def fail(ctx):
            return 1 / 0

        @node("t.two", outputs=[Output("a", NUMBER), Output("b", NUMBER)])
        def two(ctx):
            return 1
        """,
    )
    load(reg, tmp_path)
    g = Graph(reg)
    g.add_node("t.fail", id="f")
    g.add_node("t.two", id="t")
    r = Engine(reg).evaluate(g, None, RunMode.FULL, SamplingSettings())
    assert r["f"].status == Status.ERROR and "division by zero" in r["f"].error
    assert r["t"].status == Status.ERROR and "return a tuple of 2 values" in r["t"].error


def test_saving_the_file_reloads_and_invalidates_cache(tmp_path, reg):
    src = '@node("t.k", outputs=[Output("v", NUMBER)])\ndef k(ctx):\n    return {value}\n'
    path = write(tmp_path, "k.py", src.format(value=1))
    load(reg, tmp_path)
    v1 = reg.get("t.k").version
    g = Graph(reg)
    g.add_node("t.k", id="k")
    engine = Engine(reg)
    assert engine.evaluate(g, None, RunMode.FULL, SamplingSettings())["k"].outputs == {"v": 1}
    path.write_text(HEADER + src.format(value=2), encoding="utf-8")
    load(reg, tmp_path)
    assert reg.get("t.k").version != v1
    assert engine.evaluate(g, None, RunMode.FULL, SamplingSettings())["k"].outputs == {"v": 2}
    path.unlink()
    load(reg, tmp_path)
    assert "t.k" not in reg and not reg.python_nodes  # removed with its file


def test_builtin_ids_are_kept_and_trust(tmp_path, reg):
    write(
        tmp_path,
        "x.py",
        '@node("qnodes.number")\ndef n(ctx):\n    pass\n@node("t.p")\ndef p(ctx):\n    pass\n',
    )
    errors = load(reg, tmp_path)
    assert any("is a built-in node" in e for e in errors)
    assert reg.get("qnodes.number").label != "N"
    g = Graph(reg)
    g.add_node("t.p", id="p")
    found = trust.risks(g, reg)
    assert [r.node_id for r in found] == ["p"] and "Python node installed on this computer" in found[0].what


def test_sdk_checks_declarations():
    with pytest.raises(SDKError):
        node("has space")
    with pytest.raises(SDKError):
        Input("not a name", NUMBER).socket()
    with pytest.raises(SDKError):
        Input("f", "file", file="upload").socket()
    s = Input("path", "file", file="save", extension=".tif").socket()
    assert s.meta == {"widget": "save_file", "extension": "tif"}
    s = Input("fld", STRING_T, field_of="layer").socket()
    assert s.meta == {"widget": "field", "parent": "layer"}
    assert Output("o", "vector").socket().type == SocketType.VECTOR


STRING_T = SocketType.STRING
