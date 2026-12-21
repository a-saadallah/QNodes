"""Node providers that need QGIS."""

from __future__ import annotations

from pathlib import Path

from qgis.core import Qgis, QgsApplication, QgsMessageLog

from ..core import builtin_nodes, fields
from ..core.manifest import discover_manifests, make_node_type
from ..core.registry import NodeRegistry
from . import group_library, io_nodes, pdal_nodes, processing_nodes, python_nodes, quick_styles, style_nodes
from .io_adapter import QgisIOAdapter

LOG_TAG = "QNodes"
BUNDLED_PACKS = Path(__file__).resolve().parents[1] / "nodepacks"


def user_packs_dir() -> Path:
    """<QGIS profile>/qnodes/nodepacks: where users drop their own node packs."""
    return Path(QgsApplication.qgisSettingsDirPath()) / "qnodes" / "nodepacks"


def build_registry() -> NodeRegistry:
    registry = NodeRegistry()
    builtin_nodes.register(registry)
    fields.register(registry)
    io_nodes.register(registry)
    style_nodes.register(registry)
    quick_styles.register(registry)
    pdal_nodes.register(registry)  # point cloud stages run as one PDAL pipeline
    registry.output_sampler = io_nodes.sample_outputs  # previews of data made by a node (random points)
    added, skipped = processing_nodes.register(registry)
    QgsMessageLog.logMessage(
        f"{added} Processing algorithms available as nodes ({skipped} skipped)",
        LOG_TAG,
        Qgis.MessageLevel.Info,
    )

    io = QgisIOAdapter()
    for folder in (BUNDLED_PACKS, user_packs_dir()):
        if not folder.is_dir():
            continue
        manifests, errors = discover_manifests(folder)
        for m in manifests:
            registry.register(make_node_type(m, io), replace=True)  # user packs override bundled
            registry.manifests[m.id] = m
        for e in errors:
            QgsMessageLog.logMessage(e, LOG_TAG)
    group_library.configure()  # saved node groups, offered in the add-node search
    python_nodes.load(registry)  # your own nodes written in Python (qnodes/sdk.py)
    return registry
