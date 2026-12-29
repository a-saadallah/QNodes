"""PDAL pipeline nodes in QGIS (core/pdalpipe.py): finds the PDAL program, turns point
cloud layers into files and opens the results as layers."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import Any

from qgis.core import QgsApplication, QgsRasterLayer

from ..core import pdalpipe
from ..core.manifest import PLATFORMS, ManifestError, ToolManifest, resolve_executable
from ..core.registry import NodeContext, NodeRegistry
from ..core.sockets import SocketDef, SocketType
from . import runtime
from .io_adapter import QgisIOAdapter

SETTING = "pdal"
# Only for the settings dialog (⚙ › PDAL program): the pipeline nodes are no node pack.
PDAL_TOOL = ToolManifest(
    id="qnodes.pdal_pipeline",
    label="PDAL pipeline nodes",
    category=pdalpipe.CATEGORY,
    command="",
    executable={p: "{config.pdal}" for p in PLATFORMS},
    inputs=[],
    outputs=[],
    settings={
        SETTING: {
            "label": "PDAL program",
            "type": "file",
            "find": "pdal",
            "description": "Optional: leave it empty to use the PDAL that comes with QGIS. "
            "Used by the Point Cloud › PDAL pipeline nodes.",
        }
    },
)
SOURCE_FORMATS = ["laz", "las", "e57", "ply"]  # files PDAL reads as they are; others are converted
_SOURCE = SocketDef("points", SocketType.POINTCLOUD, meta={"format": SOURCE_FORMATS})


def _exe(name: str) -> str:
    return name + ".exe" if os.name == "nt" else name


def candidates() -> list[str]:
    """Where QGIS installs keep pdal: next to QGIS (OSGeo4W, macOS bundle) or on PATH."""
    out = []
    on_path = shutil.which("pdal")
    if on_path:
        out.append(on_path)
    prefix = QgsApplication.prefixPath()
    roots = [
        os.environ.get("OSGEO4W_ROOT", ""),
        os.path.join(prefix, "..", ".."),  # OSGeo4W: <root>/apps/qgis → <root>/bin
        prefix,
        os.path.join(prefix, "..", "MacOS"),  # macOS: QGIS.app/Contents/MacOS/bin
        os.path.dirname(sys.executable),
        os.path.join(os.path.dirname(sys.executable), ".."),
    ]
    for root in roots:
        if root:
            for folder in (os.path.join(root, "bin"), root):
                out.append(os.path.normpath(os.path.join(folder, _exe("pdal"))))
    return out


def find_pdal(config: dict[str, Any]) -> str:
    """The pdal program: the PDAL program setting, else the one that comes with QGIS."""
    if config.get(SETTING):
        exe = resolve_executable(PDAL_TOOL, config)  # a file, or a folder with pdal inside
        if not os.path.isfile(exe):
            raise ManifestError(f"PDAL program not found: {exe} (QNodes toolbar › Settings)")
        return exe
    for path in candidates():
        if os.path.isfile(path):
            return path
    raise ManifestError(
        "PDAL was not found. It comes with QGIS (OSGeo4W, the QGIS installers); "
        "else install PDAL and choose the pdal program in QNodes toolbar › Settings › PDAL program."
    )


_STAGES: dict[str, str] = {}  # pdal program -> its `pdal --drivers` text


def has_stage(exe: str, name: str) -> bool:
    """Does this PDAL have a stage (writers.copc came with PDAL 2.4)? Asked once per program."""
    if exe not in _STAGES:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            r = subprocess.run(  # nosec B603 - the PDAL program found or set by the user
                [exe, "--drivers"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=60,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
            )
            _STAGES[exe] = r.stdout
        except (OSError, subprocess.SubprocessError):
            return True  # let the pipeline say what is wrong
    return name in _STAGES[exe]


def make_host(io: QgisIOAdapter | None = None) -> pdalpipe.PdalHost:
    io = io or QgisIOAdapter()

    def to_source(ctx: NodeContext, value: Any) -> str:
        if isinstance(value, str):
            if not os.path.exists(value):
                raise pdalpipe.PdalError(f"point cloud file not found: {value}")
            return value
        return io.to_file(value, _SOURCE, ctx)

    def open_pointcloud(path: str, ctx: NodeContext):
        # On the main thread; COPC results open with "copc" (see runtime.pointcloud_on_main)
        layer = runtime.pointcloud_on_main(path, os.path.basename(path).split(".", 1)[0], "pdal", ctx)
        if not layer.isValid():
            raise pdalpipe.PdalError(f"the PDAL result could not be opened: {path}")
        return layer

    def open_raster(path: str, ctx: NodeContext):
        layer = QgsRasterLayer(path, os.path.basename(path).split(".", 1)[0])
        if not layer.isValid():
            raise pdalpipe.PdalError(f"the PDAL result could not be opened: {path}")
        return layer

    return pdalpipe.PdalHost(
        to_source=to_source,
        find_pdal=lambda ctx: find_pdal(ctx.config),
        open_pointcloud=open_pointcloud,
        open_raster=open_raster,
        has_stage=lambda ctx, name: has_stage(find_pdal(ctx.config), name),
    )


def register(registry: NodeRegistry) -> None:
    for node_type in pdalpipe.node_types(make_host()):
        registry.register(node_type)
    registry.manifests[PDAL_TOOL.id] = PDAL_TOOL  # the PDAL program row in ⚙ Settings
