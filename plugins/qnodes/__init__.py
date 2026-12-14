"""QNodes: node-based, non-destructive processing for QGIS."""


def classFactory(iface):  # noqa: N802 (QGIS API)
    from .plugin import QNodesPlugin

    return QNodesPlugin(iface)
