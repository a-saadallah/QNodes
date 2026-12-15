"""Store QGIS parameter values as JSON, and turn them back into QGIS values.

Node values are saved in .qgn files and the QGIS project, and hashed for the
result cache, so they must be plain JSON. Processing widgets return QGIS
objects (data-defined properties, CRSs, rectangles, colours, ...): `encode`
converts them, `decode` restores what Processing needs. Where Processing
accepts a string form (extent, point, CRS, geometry, colour, date) that form
is stored, so saved graphs stay readable and portable.

Only the types listed here are ever created when decoding: a graph file
cannot make QNodes build arbitrary objects.
"""

from __future__ import annotations

from typing import Any

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsGeometry,
    QgsMapLayer,
    QgsPointXY,
    QgsProcessingFeatureSourceDefinition,
    QgsProperty,
    QgsRectangle,
)
from qgis.PyQt.QtCore import QDate, QDateTime, QTime, QVariant
from qgis.PyQt.QtGui import QColor

from ..core.values import QGIS_VALUE_KEY as KEY

try:
    from qgis.core import QgsReferencedPointXY, QgsReferencedRectangle
except ImportError:  # pragma: no cover
    QgsReferencedPointXY = QgsReferencedRectangle = ()  # type: ignore[assignment,misc]


def _crs_text(crs: QgsCoordinateReferenceSystem) -> str:
    if not crs.isValid():
        return ""
    return crs.authid() or crs.toWkt()


def _num(v: float) -> str:
    return repr(float(v))


def _enum_int(e: Any) -> int:
    return int(e.value) if hasattr(e, "value") else int(e)


def encode(value: Any) -> Any:
    """QGIS/Qt value -> JSON value. Raises TypeError for values that cannot be stored."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, QVariant):
        if value.isNull():
            return None
        return encode(value.value())
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    if isinstance(value, dict):
        return {str(k): encode(v) for k, v in value.items()}
    if isinstance(value, QgsProperty):
        return _encode_property(value)
    if isinstance(value, QgsProcessingFeatureSourceDefinition):
        return {
            KEY: "source",
            "source": _encode_property(value.source),
            "selected": bool(value.selectedFeaturesOnly),
            "limit": int(value.featureLimit),
        }
    if QgsReferencedRectangle and isinstance(value, QgsReferencedRectangle):
        crs = _crs_text(value.crs())
        return _rect_text(value) + (f" [{crs}]" if crs else "")
    if isinstance(value, QgsRectangle):
        return _rect_text(value)
    if QgsReferencedPointXY and isinstance(value, QgsReferencedPointXY):
        crs = _crs_text(value.crs())
        return f"{_num(value.x())},{_num(value.y())}" + (f" [{crs}]" if crs else "")
    if isinstance(value, QgsPointXY):
        return f"{_num(value.x())},{_num(value.y())}"
    if isinstance(value, QgsCoordinateReferenceSystem):
        return _crs_text(value) or None
    if isinstance(value, QgsGeometry):
        return None if value.isNull() else value.asWkt()
    if isinstance(value, QColor):
        return value.name(QColor.NameFormat.HexArgb) if value.isValid() else None
    if isinstance(value, (QDateTime, QDate, QTime)):
        from qgis.PyQt.QtCore import Qt

        return value.toString(Qt.DateFormat.ISODate) if value.isValid() else None
    if isinstance(value, QgsMapLayer):
        return value.id()
    raise TypeError(f"cannot store a {type(value).__name__} value")


def _rect_text(r: QgsRectangle) -> str:
    return ",".join(_num(v) for v in (r.xMinimum(), r.xMaximum(), r.yMinimum(), r.yMaximum()))


def _encode_property(p: QgsProperty) -> dict[str, Any]:
    out: dict[str, Any] = {KEY: "property", "active": bool(p.isActive())}
    kind = _enum_int(p.propertyType())
    if kind == 2:  # field based
        out["field"] = p.field()
    elif kind == 3:  # expression based
        out["expression"] = p.expressionString()
    else:
        out["value"] = encode(p.staticValue())
    return out


def decode(value: Any) -> Any:
    """JSON value -> what Processing expects."""
    if isinstance(value, list):
        return [decode(v) for v in value]
    if not isinstance(value, dict):
        return value
    kind = value.get(KEY)
    if kind == "property":
        active = bool(value.get("active", True))
        if "expression" in value:
            return QgsProperty.fromExpression(str(value["expression"]), active)
        if "field" in value:
            return QgsProperty.fromField(str(value["field"]), active)
        return QgsProperty.fromValue(decode(value.get("value")), active)
    if kind == "source":
        src = decode(value.get("source"))
        d = QgsProcessingFeatureSourceDefinition(
            src.staticValue() if isinstance(src, QgsProperty) else str(src), bool(value.get("selected"))
        )
        d.featureLimit = int(value.get("limit", -1))
        return d
    return {k: decode(v) for k, v in value.items()}


def expression_property(expression: str) -> dict[str, Any]:
    """The stored form of a data-defined (expression) value."""
    return {KEY: "property", "active": True, "expression": expression}


def is_property(value: Any) -> bool:
    return isinstance(value, dict) and value.get(KEY) == "property"
