"""Runs inside the official QGIS Docker images (see .github/workflows/ci.yml).

Checks that the plugin's QGIS layer imports, Processing algorithms become
nodes, and a small graph evaluates with preview sampling.
"""

import importlib.util
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The repository root is the plugin; import it as package "qnodes".
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "qnodes", os.path.join(_ROOT, "__init__.py"), submodule_search_locations=[_ROOT]
)
sys.modules["qnodes"] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sys.modules["qnodes"])
sys.path.append("/usr/share/qgis/python/plugins")

from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsPointXY, QgsVectorLayer  # noqa: E402

app = QgsApplication([], False)
app.initQgis()
sys.path.append(os.path.join(QgsApplication.pkgDataPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402

Processing.initialize()

from qnodes.core import Engine, Graph, RunMode, SamplingMode, SamplingSettings, Status  # noqa: E402
from qnodes.qgis_nodes import build_registry  # noqa: E402

registry = build_registry()
print(f"{len(registry)} node types")
assert len(registry) > 200, "Processing algorithms were not registered"
assert "native:buffer" in registry

layer = QgsVectorLayer("Point?crs=EPSG:3857", "pts", "memory")
feats = []
for i in range(1000):
    f = QgsFeature()
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(i % 100, i // 100)))
    feats.append(f)
layer.dataProvider().addFeatures(feats)

g = Graph(registry)
g.add_node("qnodes.vector_input", id="in", values={"layer": layer})
g.add_node("native:buffer", id="buf", values={"DISTANCE": 0.4})
g.connect("in", "layer", "buf", "INPUT")
engine = Engine(registry)

preview = engine.evaluate(
    g, mode=RunMode.PREVIEW, sampling=SamplingSettings(mode=SamplingMode.RANDOM, fraction=0.1)
)
assert preview["buf"].status == Status.OK, preview["buf"].error
n_preview = preview["buf"].outputs["OUTPUT"].featureCount()

full = engine.evaluate(g, mode=RunMode.FULL)
assert full["buf"].status == Status.OK, full["buf"].error
n_full = full["buf"].outputs["OUTPUT"].featureCount()
print(f"preview features: {n_preview}, full features: {n_full}")
assert n_full == 1000 and 50 < n_preview < 150

# Preview region holds the chosen share of the features, also when the data is
# dense in the middle (a box of 10 % of the area would hold nearly all of them).
dense = QgsVectorLayer("Point?crs=EPSG:3857", "dense", "memory")
feats = []
for i in range(1000):
    f = QgsFeature()
    x, y = (500 + i % 30, 500 + i // 30 % 30) if i % 10 else (i % 100 * 10, i // 100 * 100)
    f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
    feats.append(f)
dense.dataProvider().addFeatures(feats)
g2 = Graph(registry)
g2.add_node("qnodes.vector_input", id="in", values={"layer": dense})
region = engine.evaluate(
    g2, mode=RunMode.PREVIEW, sampling=SamplingSettings(mode=SamplingMode.REGION, fraction=0.1)
)
n_region = region["in"].outputs["layer"].featureCount()
print(f"region preview of dense data: {n_region} of 1000")
assert 90 <= n_region <= 160, n_region
del region, dense

# A node that makes data without inputs (random points) is sampled too.
g3 = Graph(registry)
g3.add_node(
    "native:randompointsinextent",
    id="rp",
    values={"EXTENT": "0,1000,0,1000 [EPSG:3857]", "POINTS_NUMBER": 200, "TARGET_CRS": "EPSG:3857"},
)
first10 = SamplingSettings(mode=SamplingMode.FIRST_N, first_n=10)
made = engine.evaluate(g3, mode=RunMode.PREVIEW, sampling=first10)["rp"]
assert made.status == Status.OK, made.error
assert made.outputs["OUTPUT"].featureCount() == 10 and made.sampling_label == "PREVIEW first 10"
made = engine.evaluate(g3, mode=RunMode.FULL)["rp"]
assert made.outputs["OUTPUT"].featureCount() == 200 and made.sampling_label == ""
print("random points: 10 in preview, 200 in full")
del made

app.exitQgis()
print("OK")
