"""PDAL pipeline nodes: point cloud stages joined into one PDAL pipeline.

Stage nodes (Outliers, Ground, Keep classes, …) do not touch the data. Each adds a
stage to the pipeline it receives, like field nodes add to an expression. A writer
node at the end (→ Point cloud, → Raster) runs the whole pipeline once with
`pdal pipeline`, so a chain of five stages reads and writes the points one time.

Pure Python: no QGIS imports. The host (qgis_nodes/pdal_nodes.py) supplies how a
layer becomes a file, where PDAL is and how results are opened (`PdalHost`).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .registry import NodeContext, NodeType, RunPolicy
from .sockets import SocketDef, SocketType

T = SocketType
CATEGORY = "Point Cloud / PDAL pipeline"
PIPE = "pipeline"  # name of the pipeline input and output of every stage node


class PdalError(Exception):
    pass


@dataclass(frozen=True)
class Pipeline:
    """A point cloud file and the PDAL stages to apply to it, in order.

    Only strings and plain dicts: safe to pass between threads and to keep in the cache."""

    source: str
    stages: tuple[dict, ...] = ()

    def then(self, *stages: dict) -> Pipeline:
        return Pipeline(self.source, self.stages + tuple(stages))

    def to_json(self, writer: dict) -> list:
        return [{"type": "readers." + reader_for(self.source), "filename": self.source}, *self.stages, writer]

    def describe(self) -> str:
        return " → ".join([_ext(self.source) or "points", *(short_name(s) for s in self.stages)])


def reader_for(path: str) -> str:
    """The PDAL reader for a file (PDAL can guess too, but not for every name, e.g. .copc.laz)."""
    p = path.lower()
    if p.endswith(".copc.laz"):
        return "copc"
    if p.endswith("ept.json"):
        return "ept"
    return {".las": "las", ".laz": "las", ".e57": "e57", ".ply": "ply", ".txt": "text", ".csv": "text"}.get(
        os.path.splitext(p)[1], "las"
    )


def _ext(path: str) -> str:
    p = path.lower()
    return "copc" if p.endswith(".copc.laz") else os.path.splitext(p)[1].lstrip(".")


def short_name(stage: dict) -> str:
    """How a stage is written on the node: 'smrf', 'range Classification[2:2]', …"""
    kind = str(stage.get("type", "?")).split(".", 1)[-1]
    detail = {"range": "limits", "expression": "expression", "assign": "value", "reprojection": "out_srs"}
    key = detail.get(kind)
    if key and stage.get(key):
        return f"{kind}({stage[key]})"
    return kind


def stage(kind: str, **options: Any) -> dict:
    """A stage dict without unset (None or empty) options."""
    return {"type": kind, **{k: v for k, v in options.items() if v not in (None, "")}}


# ---- turning socket values into PDAL options -----------------------------------------------------


def classes_limits(text: Any, keep: bool = True) -> str:
    """'2, 6, 9' → 'Classification[2:2],Classification[6:6],Classification[9:9]' (or ![…] to drop)."""
    parts = [p for p in re.split(r"[\s,;]+", str(text or "")) if p]
    if not parts:
        raise PdalError("no classes given (e.g. 2, 6)")
    out = []
    for p in parts:
        lo, _, hi = p.partition("-")
        if not lo.isdigit() or (hi and not hi.isdigit()):
            raise PdalError(f"'{p}' is not a class number (use e.g. 2, 6 or 3-5)")
        out.append(f"Classification{'' if keep else '!'}[{lo}:{hi or lo}]")
    return ",".join(out)


def crs_text(value: Any) -> str | None:
    """A CRS socket value as PDAL understands it (EPSG:2056, WKT, PROJ)."""
    if value in (None, ""):
        return None
    if hasattr(value, "crs") and callable(value.crs):  # a layer: its CRS
        value = value.crs()
    if hasattr(value, "authid"):  # QgsCoordinateReferenceSystem
        return value.authid() or value.toWkt() or None
    return str(value).strip() or None


_EXTENT_RE = re.compile(
    r"^\s*([-\d.eE+]+)\s*,\s*([-\d.eE+]+)\s*,\s*([-\d.eE+]+)\s*,\s*([-\d.eE+]+)\s*(?:\[(.*)\])?\s*$"
)


def extent_bounds(value: Any) -> tuple[str, str | None]:
    """An extent socket value as PDAL bounds '([xmin, xmax], [ymin, ymax])' and its CRS (or None).

    Takes Processing's text form 'xmin,xmax,ymin,ymax [EPSG:…]', a rectangle, or a layer (its extent)."""
    crs = None
    if hasattr(value, "extent") and callable(value.extent):  # a layer
        crs = crs_text(value)
        value = value.extent()
    if hasattr(value, "xMinimum"):
        if hasattr(value, "crs") and callable(value.crs) and crs is None:  # QgsReferencedRectangle
            crs = crs_text(value.crs())
        x0, x1, y0, y1 = value.xMinimum(), value.xMaximum(), value.yMinimum(), value.yMaximum()
    else:
        m = _EXTENT_RE.match(str(value or ""))
        if not m:
            raise PdalError(f"'{value}' is not an extent (xmin,xmax,ymin,ymax [CRS])")
        x0, x1, y0, y1 = (float(m.group(i)) for i in range(1, 5))
        crs = (m.group(5) or "").strip() or None
    if x1 <= x0 or y1 <= y0:
        raise PdalError("the extent is empty")
    return f"([{x0!r}, {x1!r}], [{y0!r}, {y1!r}])", crs


def json_options(text: Any) -> dict:
    text = str(text or "").strip()
    if not text:
        return {}
    try:
        opts = json.loads(text)
    except ValueError as exc:
        raise PdalError(f"options are not valid JSON: {exc}") from None
    if not isinstance(opts, dict):
        raise PdalError('options must be a JSON object, e.g. {"radius": 2}')
    return opts


# ---- the stage nodes ------------------------------------------------------------------------------


@dataclass
class StageSpec:
    id: str
    label: str
    description: str
    inputs: list[SocketDef]
    build: Callable[[dict[str, Any]], list[dict]]  # input values → the stages to add
    pdal_docs: str = ""  # PDAL stage(s), for the description


def _num(name: str, default: float, label: str | None = None, **meta: Any) -> SocketDef:
    return SocketDef(name, T.NUMBER, label, default, meta=meta)


def _int(name: str, default: int, label: str | None = None, **meta: Any) -> SocketDef:
    return SocketDef(name, T.INTEGER, label, default, meta=meta)


def _outliers(v: dict) -> list[dict]:
    method = "radius" if v.get("method") == 1 else "statistical"
    if method == "radius":
        s = stage("filters.outlier", method=method, radius=v.get("radius"), min_k=v.get("min_k"))
    else:
        s = stage("filters.outlier", method=method, mean_k=v.get("mean_k"), multiplier=v.get("multiplier"))
    out = [s]
    if v.get("remove", True):
        out.append(stage("filters.range", limits="Classification![7:7]"))  # 7 = noise
    return out


def _ground(v: dict) -> list[dict]:
    out = []
    if v.get("reset", True):
        # forget ground found earlier; noise (7) marked by Remove outliers stays noise
        out.append(stage("filters.assign", value="Classification = 1 WHERE Classification == 2"))
    out.append(
        stage(
            "filters.smrf",
            slope=v.get("slope"),
            window=v.get("window"),
            threshold=v.get("threshold"),
            scalar=v.get("scalar"),
            cell=v.get("cell"),
            ignore="Classification[7:7]",
        )
    )
    if v.get("only_ground"):
        out.append(stage("filters.range", limits="Classification[2:2]"))
    return out


def _classes(v: dict) -> list[dict]:
    return [stage("filters.range", limits=classes_limits(v.get("classes"), keep=v.get("mode", 0) == 0))]


def _range(v: dict) -> list[dict]:
    limits = str(v.get("limits") or "").strip()
    if not limits:
        raise PdalError("no limits given (e.g. Z[0:50] or Intensity[100:])")
    return [stage("filters.range", limits=limits)]


def _expression(v: dict) -> list[dict]:
    expr = str(v.get("expression") or "").strip()
    if not expr:
        raise PdalError("no expression given (e.g. Z > 0 && Classification != 7)")
    return [stage("filters.expression", expression=expr)]


def _thin(v: dict) -> list[dict]:
    if v.get("method") == 1:
        return [stage("filters.voxelcenternearestneighbor", cell=v.get("spacing"))]
    return [stage("filters.sample", radius=v.get("spacing"))]


def _hag(v: dict) -> list[dict]:
    out = [stage("filters.hag_nn", count=v.get("count"))]
    if v.get("replace_z"):
        out.append(stage("filters.ferry", dimensions="HeightAboveGround=>Z"))
    return out


def _reproject(v: dict) -> list[dict]:
    srs = crs_text(v.get("crs"))
    if not srs:
        raise PdalError("no target CRS given")
    return [stage("filters.reprojection", out_srs=srs)]


def _crop(v: dict) -> list[dict]:
    if v.get("extent") in (None, ""):
        raise PdalError("no extent given")
    bounds, crs = extent_bounds(v.get("extent"))
    return [stage("filters.crop", bounds=bounds, a_srs=crs, outside=bool(v.get("outside")) or None)]


def _assign(v: dict) -> list[dict]:
    value = str(v.get("value") or "").strip()
    if not value:
        raise PdalError("nothing to assign (e.g. Classification = 2 WHERE Z < 0)")
    return [stage("filters.assign", value=value)]


SCRIPT_FILTERS = {"filters.python", "filters.julia", "filters.matlab"}  # would run code from the graph


def _custom(v: dict) -> list[dict]:
    kind = str(v.get("type") or "").strip()
    if not re.fullmatch(r"(filters)\.\w+", kind):
        raise PdalError("give a PDAL filter, e.g. filters.elm")
    if kind in SCRIPT_FILTERS:
        raise PdalError(f"{kind} runs scripts and is not offered here: write a Python node instead")
    return [{"type": kind, **json_options(v.get("options"))}]


STAGES: list[StageSpec] = [
    StageSpec(
        "pdal.outliers",
        "Remove outliers",
        "Finds noise points (far from their neighbours) and removes them, or only marks them as class 7.",
        [
            _int("method", 0, choices=["Statistical", "Radius"]),
            _int("mean_k", 8, "Neighbours (statistical)", min=1),
            _num("multiplier", 2.0, "Std. multiplier (statistical)", min=0),
            _num("radius", 1.0, "Radius (radius)", min=0),
            _int("min_k", 2, "Min. neighbours (radius)", min=1),
            SocketDef("remove", T.BOOL, "Remove noise", True),
        ],
        _outliers,
        "filters.outlier",
    ),
    StageSpec(
        "pdal.ground",
        "Classify ground (SMRF)",
        "Marks ground points as class 2 with the Simple Morphological Filter. "
        "Tick 'Only ground' to keep the ground points only (for a DTM).",
        [
            _num("slope", 0.15, "Slope", min=0),
            _num("window", 18.0, "Max. window (m)", min=0),
            _num("threshold", 0.5, "Elevation threshold", min=0),
            _num("scalar", 1.25, "Elevation scalar", min=0),
            _num("cell", 1.0, "Cell size", min=0),
            SocketDef("reset", T.BOOL, "Forget earlier ground", True),
            SocketDef("only_ground", T.BOOL, "Only ground", False),
        ],
        _ground,
        "filters.smrf",
    ),
    StageSpec(
        "pdal.classes",
        "Keep classes",
        "Keeps (or drops) points of the given classes: "
        "2 ground, 3-5 vegetation, 6 building, 7 noise, 9 water.",
        [
            SocketDef("classes", T.STRING, None, "2"),
            _int("mode", 0, choices=["Keep these", "Drop these"]),
        ],
        _classes,
        "filters.range",
    ),
    StageSpec(
        "pdal.range",
        "Filter by range",
        "Keeps points whose values are in a range, e.g. Z[0:50], Intensity[100:] or ReturnNumber[1:1]. "
        "Several ranges separated by commas.",
        [SocketDef("limits", T.STRING, None, "Z[0:]")],
        _range,
        "filters.range",
    ),
    StageSpec(
        "pdal.expression",
        "Filter by expression",
        "Keeps points for which a PDAL expression is true, e.g. Z > 0 && Classification != 7.",
        [SocketDef("expression", T.STRING, None, "Classification != 7")],
        _expression,
        "filters.expression",
    ),
    StageSpec(
        "pdal.thin",
        "Thin points",
        "Fewer points with an even spacing: at most one point within the spacing (Poisson) or one per voxel.",
        [
            _int("method", 0, choices=["Poisson (radius)", "Voxel"]),
            _num("spacing", 1.0, "Spacing", min=0),
        ],
        _thin,
        "filters.sample, filters.voxelcenternearestneighbor",
    ),
    StageSpec(
        "pdal.hag",
        "Height above ground",
        "Adds a HeightAboveGround value to each point from the nearest ground points (class 2: "
        "classify ground first). Tick 'Replace Z' to use the height as Z (for a canopy height model).",
        [_int("count", 1, "Ground neighbours", min=1), SocketDef("replace_z", T.BOOL, "Replace Z", False)],
        _hag,
        "filters.hag_nn",
    ),
    StageSpec(
        "pdal.reproject",
        "Reproject points",
        "Transforms the points to another CRS.",
        [SocketDef("crs", T.CRS, "Target CRS", "EPSG:4326")],
        _reproject,
        "filters.reprojection",
    ),
    StageSpec(
        "pdal.crop",
        "Crop to extent",
        "Keeps the points inside (or outside) an extent. Link a layer to use its extent.",
        [SocketDef("extent", T.EXTENT, None, None), SocketDef("outside", T.BOOL, "Keep outside", False)],
        _crop,
        "filters.crop",
    ),
    StageSpec(
        "pdal.assign",
        "Assign values",
        "Sets a value on points, optionally only where a condition holds, "
        "e.g. Classification = 7 WHERE Z < 0.",
        [SocketDef("value", T.STRING, None, "Classification = 1")],
        _assign,
        "filters.assign",
    ),
    StageSpec(
        "pdal.custom",
        "PDAL filter",
        "Any PDAL filter by name with its options as JSON, e.g. filters.elm or "
        'filters.voxeldownsize with {"cell": 2}. See pdal.io › Stages.',
        [
            SocketDef("type", T.STRING, "Filter", "filters.elm"),
            SocketDef("options", T.STRING, "Options (JSON)", "{}", meta={"multiline": True}),
        ],
        _custom,
        "",
    ),
]

STAGE_IDS = {s.id for s in STAGES}
WRITER_IDS = {"pdal.to_pointcloud", "pdal.to_raster"}
PIPELINE_IDS = STAGE_IDS | WRITER_IDS
VERSION = 1


# ---- what the host provides ----------------------------------------------------------------------


@dataclass
class PdalHost:
    """How the nodes reach QGIS (or a test double)."""

    to_source: Callable[[NodeContext, Any], str] = lambda ctx, v: str(v)  # layer/path → point cloud file
    find_pdal: Callable[[NodeContext], str] = lambda ctx: "pdal"
    run: Callable[[list[str], NodeContext], str] | None = (
        None  # args → output; None: core.manifest.run_command
    )
    open_pointcloud: Callable[[str, NodeContext], Any] = lambda path, ctx: path
    open_raster: Callable[[str, NodeContext], Any] = lambda path, ctx: path
    has_stage: Callable[[NodeContext, str], bool] = lambda ctx, name: True  # e.g. writers.copc (PDAL 2.4+)
    extras: dict[str, Any] = field(default_factory=dict)


def as_pipeline(value: Any, ctx: NodeContext, host: PdalHost) -> Pipeline:
    if isinstance(value, Pipeline):
        return value
    if value in (None, ""):
        raise PdalError("no point cloud linked into 'Points'")
    return Pipeline(host.to_source(ctx, value))


def _pipe_in() -> SocketDef:
    return SocketDef(
        PIPE, T.PIPELINE, "Points", None, meta={"description": "A point cloud or a PDAL pipeline"}
    )


def _pipe_out() -> SocketDef:
    return SocketDef(PIPE, T.PIPELINE, "Pipeline")


def stage_type(spec: StageSpec, host: PdalHost) -> NodeType:
    def compute(ctx: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
        values = {s.name: inputs.get(s.name, s.default) for s in spec.inputs}
        try:
            stages = spec.build(values)
            return {PIPE: as_pipeline(inputs.get(PIPE), ctx, host).then(*stages)}
        except PdalError as exc:
            raise PdalError(f"{spec.label}: {exc}") from None

    docs = f" (PDAL: {spec.pdal_docs})" if spec.pdal_docs else ""
    return NodeType(
        id=spec.id,
        label=spec.label,
        category=CATEGORY,
        inputs=[_pipe_in(), *spec.inputs],
        outputs=[_pipe_out()],
        compute=compute,
        description=spec.description + docs + " Runs when a → Point cloud or → Raster node at the end runs.",
        default_policy=RunPolicy.AUTO,
        version=VERSION,
    )


RASTER_STATS = ["mean", "min", "max", "idw", "count", "stdev"]


def run_pipeline(pipeline: Pipeline, writer: dict, ctx: NodeContext, host: PdalHost) -> str:
    """Write the pipeline as JSON next to the results and run it with `pdal pipeline`."""
    os.makedirs(ctx.temp_dir, exist_ok=True)
    spec = os.path.join(ctx.temp_dir, f"{ctx.node_id or 'pdal'}_{uuid.uuid4().hex[:8]}.json")
    with open(spec, "w", encoding="utf-8") as f:
        json.dump(pipeline.to_json(writer), f, indent=2)
    ctx.log(f"PDAL pipeline: {pipeline.describe()} → {short_name(writer)}")
    args = [host.find_pdal(ctx), "pipeline", spec]
    if host.run is not None:
        return host.run(args, ctx)
    from .manifest import ToolManifest, run_command

    tool = ToolManifest("pdal", "PDAL", CATEGORY, "", {}, [], [])
    return run_command(args, ctx, tool)


def _out_path(ctx: NodeContext, ext: str) -> str:
    # A fresh name per run: an earlier (cached) result keeps its file intact.
    return os.path.join(ctx.temp_dir, f"{ctx.node_id or 'pdal'}_{uuid.uuid4().hex[:8]}.{ext}")


def _finish(path: str, pipeline: Pipeline, writer: dict, ctx: NodeContext, host: PdalHost) -> None:
    try:
        run_pipeline(pipeline, writer, ctx, host)
    except BaseException:
        if os.path.exists(path):
            os.remove(path)  # half-written results must never be picked up
        raise
    if not os.path.exists(path):
        raise PdalError(f"PDAL did not write {path} (no points left after the filters?)")


def writer_types(host: PdalHost) -> list[NodeType]:
    def to_pointcloud(ctx: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
        pipeline = as_pipeline(inputs.get(PIPE), ctx, host)
        if host.has_stage(ctx, "writers.copc"):
            path = _out_path(ctx, "copc.laz")
            writer = stage("writers.copc", filename=path)
        else:  # older PDAL: QGIS indexes the LAZ file when it is shown
            path = _out_path(ctx, "laz")
            writer = stage("writers.las", filename=path, compression="laszip", forward="all")
        _finish(path, pipeline, writer, ctx, host)
        return {"pointcloud": host.open_pointcloud(path, ctx)}

    def to_raster(ctx: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
        pipeline = as_pipeline(inputs.get(PIPE), ctx, host)
        resolution = inputs.get("resolution", 1.0)
        if not resolution or float(resolution) <= 0:
            raise PdalError("→ Raster: the cell size must be above 0")
        stat = RASTER_STATS[int(inputs.get("statistic") or 0) % len(RASTER_STATS)]
        path = _out_path(ctx, "tif")
        writer = stage(
            "writers.gdal",
            filename=path,
            resolution=float(resolution),
            output_type=stat,
            dimension=str(inputs.get("dimension") or "Z").strip(),
            data_type="float32",
            nodata=-9999,
            window_size=int(inputs.get("fill") or 0) or None,
            gdaldriver="GTiff",
        )
        _finish(path, pipeline, writer, ctx, host)
        return {"raster": host.open_raster(path, ctx)}

    note = " Runs every stage before it in one go with PDAL (pdal pipeline)."
    return [
        NodeType(
            id="pdal.to_pointcloud",
            label="Pipeline → Point cloud",
            category=CATEGORY,
            inputs=[_pipe_in()],
            outputs=[SocketDef("pointcloud", T.POINTCLOUD, "Point cloud")],
            compute=to_pointcloud,
            description="Runs the PDAL pipeline and writes the points as a COPC point cloud "
            "(LAZ with PDAL before 2.4)." + note,
            default_policy=RunPolicy.AUTO,
            version=VERSION,
        ),
        NodeType(
            id="pdal.to_raster",
            label="Pipeline → Raster",
            category=CATEGORY,
            inputs=[
                _pipe_in(),
                SocketDef("resolution", T.NUMBER, "Cell size", 1.0, meta={"min": 0}),
                SocketDef("statistic", T.INTEGER, None, 0, meta={"choices": RASTER_STATS}),
                SocketDef("dimension", T.STRING, None, "Z"),
                SocketDef("fill", T.INTEGER, "Fill gaps (cells)", 0, meta={"min": 0, "advanced": True}),
            ],
            outputs=[SocketDef("raster", T.RASTER, "Raster")],
            compute=to_raster,
            description="Runs the PDAL pipeline and grids the points into a GeoTIFF (DEM, DTM, DSM, "
            "intensity, point density with 'count'). Use 'Classify ground' + 'Only ground' first for a DTM."
            + note,
            default_policy=RunPolicy.AUTO,
            version=VERSION,
        ),
    ]


def node_types(host: PdalHost | None = None) -> list[NodeType]:
    host = host or PdalHost()
    return [*(stage_type(s, host) for s in STAGES), *writer_types(host)]


# ---- shown on the node: the chain so far, without running ----------------------------------------


def node_word(type_id: str, v: dict[str, Any]) -> str:
    """One short word per stage node for the chain shown on nodes: 'outliers', 'ground only', 'class 2,6'."""

    def val(name: str) -> str:
        return str(v.get(name) if v.get(name) not in (None, "") else "…").strip()

    words = {
        "pdal.outliers": lambda: "outliers" if v.get("remove", True) else "mark noise",
        "pdal.ground": lambda: "ground only" if v.get("only_ground") else "ground",
        "pdal.classes": lambda: (
            ("class " if v.get("mode", 0) == 0 else "no class ") + val("classes").replace(" ", "")
        ),
        "pdal.range": lambda: val("limits"),
        "pdal.expression": lambda: val("expression"),
        "pdal.thin": lambda: f"thin {val('spacing')}",
        "pdal.hag": lambda: "height→Z" if v.get("replace_z") else "height",
        "pdal.reproject": lambda: "→ " + (crs_text(v.get("crs")) or "…")[:20],
        "pdal.crop": lambda: "crop outside" if v.get("outside") else "crop",
        "pdal.assign": lambda: val("value"),
        "pdal.custom": lambda: val("type").split(".", 1)[-1],
    }
    try:
        return words[type_id]()
    except Exception:  # noqa: BLE001 - only a label
        return type_id.split(".", 1)[-1]


def preview(graph, node_id: str) -> str | None:
    """'points → outliers → ground only → class 2' for a pipeline node, from the nodes
    linked before it. None: not a pipeline node."""
    from .nodegroups import reroute_source

    node = graph.nodes.get(node_id)
    if node is None or node.type_id not in PIPELINE_IDS:
        return None
    parts: list[str] = []
    seen: set[str] = set()
    current = node
    while current is not None and current.id not in seen:
        seen.add(current.id)
        if current.type_id in STAGE_IDS:
            spec = next(s for s in STAGES if s.id == current.type_id)
            values = {s.name: current.values.get(s.name, s.default) for s in spec.inputs}
            linked = {link.to_socket for link in graph.incoming(current.id)}
            for name in linked & set(values):
                values[name] = "…"  # only known after a run
            parts.insert(0, node_word(spec.id, values))
        links = graph.links_into(current.id, PIPE)
        if not links:
            parts.insert(0, "…")
            break
        src = reroute_source(graph, links[0].from_node, links[0].from_socket)
        current = graph.nodes.get(src[0]) if src else None
        if current is not None and current.type_id not in STAGE_IDS:
            parts.insert(0, "points")
            break
    return " → ".join(parts)
