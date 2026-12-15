"""QNodes: node-based, non-destructive processing for QGIS.

This file makes the folder a QGIS plugin; QGIS calls classFactory() to load it.
"""


def classFactory(iface):  # noqa: N802 (QGIS API)
    from .qnodes import QNodes

    return QNodes(iface)
