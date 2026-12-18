"""Field nodes: chains of per-feature values become one QGIS expression."""

import pytest

from qnodes.core import Engine, Graph, RunMode, builtin_nodes, fields
from qnodes.core.fields import Expr, is_atom, literal, preview, term
from qnodes.core.nodegroups import REROUTE, flatten, make_group
from qnodes.core.sampling import SamplingSettings


@pytest.fixture
def reg(registry):
    builtin_nodes.register(registry)
    fields.register(registry)
    return registry


def expr_of(graph, registry, node_id):
    flat = flatten(graph)
    results = Engine(registry).evaluate(
        flat.graph, [flat.source(node_id, "field")[0]], RunMode.FULL, SamplingSettings()
    )
    src = flat.source(node_id, "field")
    return results[src[0]].outputs["field"]


def test_literals_and_brackets():
    assert literal(None) == "NULL" and literal(True) == "TRUE" and literal(3) == "3"
    assert literal(2.0) == "2" and literal(0.25) == "0.25" and literal(float("nan")) == "NULL"
    assert literal("it's") == "'it''s'" and literal([1, "a"]) == "array(1, 'a')"
    assert fields.quote_name('my "f"') == '"my ""f"""'
    for atom in [
        '"pop"',
        "$area",
        "12",
        "-3.5",
        "'a b'",
        "round($area, 2)",
        "(1 + 2)",
        "x(centroid($geometry))",
    ]:
        assert is_atom(atom), atom
    for compound in ["1 + 2", "f(a) + g(b)", "(1) + (2)", '"a" > 3', "NOT TRUE"]:
        assert not is_atom(compound), compound
    assert term(Expr("$area * 2")) == "($area * 2)" and term(Expr('"pop"')) == '"pop"'


def test_chain_becomes_one_expression(reg):
    g = Graph(reg)
    g.add_node("qnodes.field_attribute", id="pop", values={"name": "population"})
    g.add_node("qnodes.field_geometry", id="area", values={"property": "area"})
    g.add_node("qnodes.field_math", id="dens", values={"operation": "divide"})
    g.add_node("qnodes.field_compare", id="big", values={"operation": ">", "b": 100.0})
    g.add_node("qnodes.field_logic", id="both", values={"operation": "and"})
    g.add_node("qnodes.field_compare", id="named", values={"operation": "is not empty"})
    g.add_node("qnodes.field_attribute", id="name", values={"name": "name"})
    g.connect("pop", "field", "dens", "a")
    g.connect("area", "field", "dens", "b")
    g.connect("dens", "field", "big", "a")
    g.connect("big", "field", "both", "a")
    g.connect("name", "field", "named", "a")
    g.connect("named", "field", "both", "b")
    out = expr_of(g, reg, "both")
    assert isinstance(out, Expr)
    assert out == '(("population" / $area) > 100) AND ("name" IS NOT NULL)'
    assert preview(g, "both") == out  # shown on the node before any run


def test_each_node(reg):
    def one(type_id, **values):
        g = Graph(reg)
        g.add_node(type_id, id="n", values=values)
        return expr_of(g, reg, "n")

    assert one("qnodes.field_math", a=2.0, b=3.0, operation="power") == "2 ^ 3"
    assert one("qnodes.field_math", a=1.23456, b=2.0, operation="round") == "round(1.23456, 2)"
    assert one("qnodes.field_math", a=-4.0, operation="absolute") == "abs(-4)"
    assert one("qnodes.field_compare", a=1.0, b=2.0, operation="≠") == "1 <> 2"
    assert one("qnodes.field_compare", a=1.0, operation="is empty (NULL)") == "1 IS NULL"
    assert one("qnodes.field_logic", a=True, operation="not (A)") == "NOT TRUE"
    assert one("qnodes.field_switch", condition=False, if_true=1.0, if_false=0.0) == "if(FALSE, 1, 0)"
    assert one("qnodes.field_geometry", property="centroid x") == "x(centroid($geometry))"
    assert one("qnodes.field_expression", expression="upper({a}) || '!'", a=None) == "upper(NULL) || '!'"
    g = Graph(reg)
    g.add_node("qnodes.field_attribute", id="n", values={"name": ""})
    flat = flatten(g)
    r = Engine(reg).evaluate(flat.graph, ["n"], RunMode.FULL, SamplingSettings())["n"]
    assert r.status.value == "error" and "Field" in r.error  # a name is needed


def test_values_text_reroutes_and_groups(reg):
    g = Graph(reg)
    g.add_node("qnodes.field_attribute", id="kind", values={"name": "kind"})
    g.add_node("qnodes.string", id="txt", values={"value": "o'ak"})
    g.add_node("qnodes.number", id="num", values={"value": 2.5})
    g.add_node(REROUTE, id="r")
    g.add_node("qnodes.field_compare", id="eq", values={"operation": "="})
    g.add_node("qnodes.field_expression", id="ex", values={"expression": "if({a}, {b} * 2, 0)"})
    g.connect("kind", "field", "r", "input")
    g.connect("r", "output", "eq", "a")
    g.connect("txt", "value", "eq", "b")
    g.connect("eq", "field", "ex", "a")
    g.connect("num", "value", "ex", "b")
    assert preview(g, "ex") == "if((\"kind\" = 'o''ak'), 2.5 * 2, 0)"
    assert expr_of(g, reg, "ex") == preview(g, "ex")
    node = make_group(g, ["eq"])
    assert expr_of(g, reg, "ex") == "if((\"kind\" = 'o''ak'), 2.5 * 2, 0)"
    assert preview(g, "ex") == "if(…, 2.5 * 2, 0)"  # a group's output is only known by running
    assert node.id in g.nodes


def test_field_use_line_and_missing_fields():
    missing = fields.find_missing(
        ["pop", "Name", ""], [("Blocks", ["POP", "name"]), ("Roads", ["kind"]), ("dem", None)]
    )
    assert missing == (("pop", "Roads"), ("Name", "Roads"))  # case-insensitive, rasters skipped
    assert fields.FieldUse().text() == "on  — not used yet"
    assert fields.FieldUse(unknown=1).text() == "on  … after a preview run"
    assert fields.FieldUse(layers=("Blocks",)).text() == "on  Blocks"
    warn = fields.FieldUse(layers=("Blocks", "Roads"), missing=missing)
    assert warn.text() == '⚠  no "pop" in Roads  (+1)'
    assert 'Field "Name" is not in Roads' in warn.tooltip()
