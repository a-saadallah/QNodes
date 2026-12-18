"""PDAL pipeline nodes: stage nodes build one pipeline, a writer node runs it once."""

import json
import os
import shutil
import subprocess

import pytest

from qnodes.core import Engine, Graph, RunMode, builtin_nodes, pdalpipe
from qnodes.core.pdalpipe import PdalError, PdalHost, Pipeline, classes_limits, extent_bounds
from qnodes.core.sampling import SamplingSettings
from qnodes.core.sockets import SocketType as T
from qnodes.core.sockets import can_connect


class FakeRun:
    """Stands in for pdal: records the pipeline and writes the file the writer names."""

    def __init__(self):
        self.pipelines = []

    def __call__(self, args, ctx):
        assert args[1] == "pipeline"
        with open(args[2], encoding="utf-8") as f:
            spec = json.load(f)
        self.pipelines.append(spec)
        with open(spec[-1]["filename"], "w") as f:
            f.write("result")
        return ""


@pytest.fixture
def run():
    return FakeRun()


@pytest.fixture
def reg(registry, run):
    builtin_nodes.register(registry)
    for t in pdalpipe.node_types(PdalHost(run=run)):
        registry.register(t)
    return registry


def evaluate(graph, registry, node_id, tmp_path):
    results = Engine(registry, temp_dir=str(tmp_path)).evaluate(
        graph, [node_id], RunMode.FULL, SamplingSettings()
    )
    r = results[node_id]
    assert r.error is None, r.error
    return r.outputs


def test_sockets():
    assert can_connect(T.POINTCLOUD, T.PIPELINE) and can_connect(T.FILE, T.PIPELINE)
    assert not can_connect(T.PIPELINE, T.POINTCLOUD) and not can_connect(T.VECTOR, T.PIPELINE)


def test_options():
    assert classes_limits("2, 6") == "Classification[2:2],Classification[6:6]"
    assert classes_limits("3-5", keep=False) == "Classification![3:5]"
    with pytest.raises(PdalError):
        classes_limits("ground")
    with pytest.raises(PdalError):
        classes_limits("")
    assert extent_bounds("1,3,2,4 [EPSG:2056]") == ("([1.0, 3.0], [2.0, 4.0])", "EPSG:2056")
    assert extent_bounds("1,3,2,4")[1] is None
    with pytest.raises(PdalError):
        extent_bounds("3,1,2,4")
    assert pdalpipe.reader_for("a.copc.laz") == "copc" and pdalpipe.reader_for("b.LAZ") == "las"


def test_chain_is_one_pipeline(reg, run, tmp_path):
    src = tmp_path / "in.laz"
    src.write_text("points")
    g = Graph(reg)
    g.add_node("pdal.outliers", id="noise", values={"remove": True})
    g.add_node("pdal.ground", id="ground", values={"only_ground": True})
    g.add_node("pdal.to_raster", id="dtm", values={"resolution": 2.0, "statistic": 3})
    g.connect("noise", "pipeline", "ground", "pipeline")
    g.connect("ground", "pipeline", "dtm", "pipeline")
    g.nodes["noise"].values["pipeline"] = str(src)  # a file path starts the pipeline too
    out = evaluate(g, reg, "dtm", tmp_path)
    assert len(run.pipelines) == 1  # stages do not run on their own
    spec = run.pipelines[0]
    assert spec[0] == {"type": "readers.las", "filename": str(src)}
    assert [s["type"] for s in spec] == [
        "readers.las",
        "filters.outlier",
        "filters.range",
        "filters.assign",
        "filters.smrf",
        "filters.range",
        "writers.gdal",
    ]
    assert spec[2]["limits"] == "Classification![7:7]" and spec[5]["limits"] == "Classification[2:2]"
    writer = spec[-1]
    assert writer["resolution"] == 2.0 and writer["output_type"] == "idw" and writer["dimension"] == "Z"
    assert "window_size" not in writer  # unset options are left out
    assert out["raster"] == writer["filename"] and os.path.exists(out["raster"])
    assert pdalpipe.preview(g, "dtm") == "… → outliers → ground only"  # shown on the node, no run
    assert pdalpipe.node_word("pdal.classes", {"classes": "2, 6", "mode": 1}) == "no class 2,6"


def test_each_stage_builds():
    for spec in pdalpipe.STAGES:
        values = {s.name: s.default for s in spec.inputs}
        if spec.id == "pdal.crop":
            values["extent"] = "0,10,0,10 [EPSG:2056]"
        stages = spec.build(values)
        assert stages and all(s["type"].startswith("filters.") for s in stages), spec.id
        json.dumps(stages)  # plain JSON only
    assert pdalpipe._thin({"method": 1, "spacing": 0.5}) == [
        {"type": "filters.voxelcenternearestneighbor", "cell": 0.5}
    ]
    assert pdalpipe._hag({"count": 2, "replace_z": True})[1]["dimensions"] == "HeightAboveGround=>Z"
    assert pdalpipe._custom({"type": "filters.voxeldownsize", "options": '{"cell": 2}'}) == [
        {"type": "filters.voxeldownsize", "cell": 2}
    ]
    for bad in (
        {"type": "writers.las"},
        {"type": "filters.python"},
        {"type": "filters.elm", "options": "[1]"},
    ):
        with pytest.raises(PdalError):
            pdalpipe._custom(bad)


def test_errors_name_the_node(reg, tmp_path):
    g = Graph(reg)
    g.add_node("pdal.classes", id="c", values={"classes": "ground", "pipeline": "x.laz"})
    r = Engine(reg, temp_dir=str(tmp_path)).evaluate(g, ["c"], RunMode.FULL, SamplingSettings())["c"]
    assert "Keep classes" in str(r.error) and "class number" in str(r.error)
    g = Graph(reg)
    g.add_node("pdal.to_pointcloud", id="w")
    r = Engine(reg, temp_dir=str(tmp_path)).evaluate(g, ["w"], RunMode.FULL, SamplingSettings())["w"]
    assert "Points" in str(r.error)  # the engine asks for the missing input


def test_older_pdal_writes_laz(tmp_path, run):
    host = PdalHost(run=run, has_stage=lambda ctx, name: name != "writers.copc")
    (t,) = [t for t in pdalpipe.node_types(host) if t.id == "pdal.to_pointcloud"]
    from qnodes.core.registry import NodeContext

    ctx = NodeContext(sampling=None, is_preview=False, temp_dir=str(tmp_path), node_id="w")
    out = t.compute(ctx, {"pipeline": Pipeline("in.laz")})
    assert out["pointcloud"].endswith(".laz") and not out["pointcloud"].endswith(".copc.laz")
    assert run.pipelines[-1][-1]["type"] == "writers.las"


def test_failed_run_leaves_no_file(tmp_path):
    def broken(args, ctx):
        with open(args[2], encoding="utf-8") as f:
            path = json.load(f)[-1]["filename"]
        with open(path, "w") as f:
            f.write("half")
        raise RuntimeError("pdal crashed")

    (t,) = [t for t in pdalpipe.node_types(PdalHost(run=broken)) if t.id == "pdal.to_pointcloud"]
    from qnodes.core.registry import NodeContext

    ctx = NodeContext(sampling=None, is_preview=False, temp_dir=str(tmp_path), node_id="w")
    with pytest.raises(RuntimeError):
        t.compute(ctx, {"pipeline": Pipeline("in.laz")})
    assert not list(tmp_path.glob("*.copc.laz"))


@pytest.mark.skipif(shutil.which("pdal") is None, reason="pdal not on PATH")
def test_real_pdal_accepts_the_stages(tmp_path):
    """Each stage is valid PDAL: pdal checks the pipeline without data (--validate)."""
    for spec in pdalpipe.STAGES:
        values = {s.name: s.default for s in spec.inputs}
        if spec.id == "pdal.crop":
            values["extent"] = "0,10,0,10 [EPSG:2056]"
        if spec.id == "pdal.custom":
            continue  # filters.elm: optional plugin-free, but checked in the QGIS test
        p = Pipeline(str(tmp_path / "in.las")).then(*spec.build(values))
        f = tmp_path / "p.json"
        f.write_text(json.dumps(p.to_json({"type": "writers.las", "filename": str(tmp_path / "o.las")})))
        r = subprocess.run(["pdal", "pipeline", "--validate", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, (spec.id, r.stdout, r.stderr)
