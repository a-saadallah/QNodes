"""Runs inside the official QGIS Docker images (see .github/workflows/ci.yml).

Checks that the plugin's QGIS layer imports, Processing algorithms become
nodes, and a small graph evaluates with preview sampling.
"""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugins"))
sys.path.append("/usr/share/qgis/python/plugins")

from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsPointXY, QgsVectorLayer  # noqa: E402

app = QgsApplication([], False)
app.initQgis()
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

app.exitQgis()
print("OK")
