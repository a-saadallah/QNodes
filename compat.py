"""Small shims so the same code runs on QGIS 3.28+ (Qt5) and QGIS 4 (Qt6).

Rules used everywhere in QNodes:
- import Qt only through `qgis.PyQt`
- always write fully scoped enums (Qt.AlignmentFlag.AlignLeft)
- use `exec()`, never `exec_()`
- QGIS enums that moved into `Qgis.*` in 3.36+ are resolved here
"""

from qgis.core import Qgis


def _first(*candidates):
    for get in candidates:
        try:
            return get()
        except AttributeError:
            continue
    raise AttributeError("no compatible enum found")


NO_GEOMETRY = Qgis.FeatureRequestFlag.NoGeometry  # QGIS 3.36+ and 4

QGIS_VERSION_INT = Qgis.QGIS_VERSION_INT if hasattr(Qgis, "QGIS_VERSION_INT") else 0
IS_QGIS4 = QGIS_VERSION_INT >= 40000

POLYGON_GEOMETRY = _first(
    lambda: Qgis.GeometryType.Polygon,  # 3.30+ / 4.x
    lambda: __import__("qgis.core", fromlist=["QgsWkbTypes"]).QgsWkbTypes.PolygonGeometry,  # 3.28
)
