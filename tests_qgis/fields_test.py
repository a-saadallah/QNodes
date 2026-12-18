"""Field nodes in QGIS: one expression, evaluated per feature by the node it is used in
(expression parameters and data-defined values). Runs inside QGIS (CI: the QGIS Docker images)."""

import importlib.util
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "qnodes", os.path.join(_ROOT, "__init__.py"), submodule_search_locations=[_ROOT]
)
sys.modules["qnodes"] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sys.modules["qnodes"])
sys.path.append("/usr/share/qgis/python/plugins")
from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsVectorLayer

app = QgsApplication([], True)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing

Processing.initialize()

from qgis.PyQt.QtCore import QPointF

from qnodes.core.engine import RunMode
from qnodes.core.sampling import SamplingMode
from qnodes.qgis_nodes import build_registry
from qnodes.ui.dock import QNodesDock


def pump(n=10):
    for _ in range(n):
        app.processEvents()


# 10 squares of 10 x 10 m (area 100); population 0, 1500, 3000, ...; every other one has a name
layer = QgsVectorLayer(
    "Polygon?crs=EPSG:3857&field=pop:double&field=name:string&field=r:double", "Blocks", "memory"
)
feats = []
for i in range(10):
    f = QgsFeature(layer.fields())
    x = i * 20
    f.setGeometry(QgsGeometry.fromRect(QgsGeometry.fromPointXY(QgsPointXY(x, 0)).boundingBox().buffered(5)))
    f.setAttributes([i * 1500.0, f"block {i}" if i % 2 == 0 else None, 1.0 + i])
    feats.append(f)
layer.dataProvider().addFeatures(feats)
QgsProject.instance().addMapLayer(layer)

reg = build_registry()
for type_id in ("qnodes.field_attribute", "qnodes.field_math", "qnodes.field_compare", "qnodes.field_switch"):
    assert type_id in reg, type_id

dock = QNodesDock(None, reg)
dock.show()
dock.mode_combo.setCurrentIndex(dock.mode_combo.findData(SamplingMode.NONE.value))
pump()
s = dock.scene
g = s.graph


def add(type_id, x, y, **values):
    return s.add_node(type_id, QPointF(x, y), values or None).node.id


src = add("qnodes.vector_input", 0, 0, layer=layer.id())
# density = pop / area > 40 and has a name
pop = add("qnodes.field_attribute", 0, 200, name="pop")
area = add("qnodes.field_geometry", 0, 300, property="area")
dens = add("qnodes.field_math", 250, 200, operation="divide")
big = add("qnodes.field_compare", 500, 200, operation=">", b=40.0)
name = add("qnodes.field_attribute", 250, 400, name="name")
named = add("qnodes.field_compare", 500, 400, operation="is not empty")
both = add("qnodes.field_logic", 750, 300, operation="and")
extract = add("native:extractbyexpression", 1000, 0)
view1 = add("qnodes.viewer", 1300, 0)
for a, b, c, d in [
    (pop, "field", dens, "a"),
    (area, "field", dens, "b"),
    (dens, "field", big, "a"),
    (name, "field", named, "a"),
    (big, "field", both, "a"),
    (named, "field", both, "b"),
    (src, "layer", extract, "INPUT"),
    (both, "field", extract, "EXPRESSION"),
    (extract, "OUTPUT", view1, "layer"),
]:
    g.connect(a, b, c, d)
s._rebuild()

# the expression shows on the node before any run
formula = s.node_items[both].formula
print("formula:", formula)
assert formula == '(("pop" / $area) > 40) AND ("name" IS NOT NULL)', formula

# Switch -> Field calculator: a new field per feature
sw = add("qnodes.field_switch", 750, 600, if_true=1.0, if_false=0.0)
calc = add("native:fieldcalculator", 1000, 600, FIELD_NAME="dense", FIELD_TYPE=0)
view2 = add("qnodes.viewer", 1300, 600)
g.connect(big, "field", sw, "condition")
g.connect(src, "layer", calc, "INPUT")
g.connect(sw, "field", calc, "FORMULA")
g.connect(calc, "OUTPUT", view2, "layer")
# a per-feature Buffer distance: "r" * 2 (data-defined value)
r = add("qnodes.field_attribute", 0, 800, name="r")
twice = add("qnodes.field_math", 250, 800, operation="multiply", b=2.0)
buf = add("native:buffer", 1000, 900)
view3 = add("qnodes.viewer", 1300, 900)
g.connect(r, "field", twice, "a")
g.connect(src, "layer", buf, "INPUT")
g.connect(twice, "field", buf, "DISTANCE")
g.connect(buf, "OUTPUT", view3, "layer")
s._rebuild()


def run_and_wait():
    dock.run(RunMode.PREVIEW)
    t0 = time.time()
    while dock.task is not None and time.time() - t0 < 120:
        pump()
        time.sleep(0.05)
    pump(20)


run_and_wait()
errors = {n: i.error for n, i in s.node_items.items() if i.status == "error"}
assert not errors, errors


def result(viewer):
    lid = dock.viewer_layers[(dock.active.id, viewer)]
    return QgsProject.instance().mapLayer(lid)


# pop / 100 > 40  <=>  pop > 4000: blocks 3..9; with a name: 4, 6, 8
kept = sorted(f["name"] for f in result(view1).getFeatures())
assert kept == ["block 4", "block 6", "block 8"], kept
dense = {int(f["pop"]): f["dense"] for f in result(view2).getFeatures()}
assert dense[0] == 0 and dense[3000] == 0 and dense[4500] == 1 and dense[13500] == 1, dense
areas = sorted(round(f.geometry().area()) for f in result(view3).getFeatures())
assert areas[0] < areas[-1] and len(set(areas)) == 10, areas  # each block buffered by its own distance

# the Attribute picker lists the fields of the layer the expression is used in
layers, pending = s.downstream_layers(pop)
assert layers and [f.name() for f in layers[0].fields()][:3] == ["pop", "name", "r"], layers
assert pending is None

# each field node shows the layer it is used on, and warns about a field that layer lacks
use = s.node_items[pop].field_use
assert use is not None and use.layers == ("Blocks",) and not use.missing, use
assert s.node_items[both].field_use.text() == "on  Blocks", s.node_items[both].field_use
s.set_value(pop, "name", "popul")
use = s.node_items[pop].field_use
assert use.missing == (("popul", "Blocks"),) and use.text().startswith("\u26a0"), use
assert not s.node_items[both].field_use.missing  # only the node that names the field warns
expr = add("qnodes.field_expression", 0, 1100, expression='"r" + "nope" + {a}')
g.connect(expr, "field", buf, "DISTANCE")  # replaces the link from "twice"
s._rebuild()
assert s.node_items[expr].field_use.missing == (("nope", "Blocks"),), s.node_items[expr].field_use
assert s.node_items[twice].field_use.text() == "on  \u2014 not used yet", s.node_items[twice].field_use
s.set_value(pop, "name", "pop")
assert not s.node_items[pop].field_use.missing

# a changed value updates the formula at once
s.set_value(big, "b", 10.0)
assert s.node_items[both].formula.startswith('(("pop" / $area) > 10)'), s.node_items[both].formula

dock.shutdown()
QgsProject.instance().clear()
pump()
app.exitQgis()
print("OK")
