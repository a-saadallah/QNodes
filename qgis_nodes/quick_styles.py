"""Quick style nodes: the everyday looks, set with plain fields on the node.

Single colour, Categorized, Graduated, Raster colours and Simple labels build
their renderer (or labels) from their inputs on every run, so:

- the inputs are normal sockets: a Number node can drive a line width;
- classes come from the data that arrives: a preview classifies the preview
  sample, a full run classifies all the data (no values without a class);
- like the Style and Labels nodes, they put the look on a copy of the layer
  and never change its data, so changing a colour re-runs nothing before them.

For anything these do not offer, use the Style / Labels nodes (QGIS's own dialogs).
"""

from __future__ import annotations

import hashlib
import warnings
from typing import Any

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsClassificationEqualInterval,
    QgsClassificationJenks,
    QgsClassificationPrettyBreaks,
    QgsClassificationQuantile,
    QgsClassificationStandardDeviation,
    QgsColorRampShader,
    QgsGradientColorRamp,
    QgsGraduatedSymbolRenderer,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsRasterBandStats,
    QgsRasterLayer,
    QgsRasterShader,
    QgsRendererCategory,
    QgsSingleBandPseudoColorRenderer,
    QgsSingleSymbolRenderer,
    QgsStyle,
    QgsSymbol,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QColor

from ..core.registry import NodeContext, NodeRegistry, NodeType
from ..core.sockets import SocketDef, SocketType
from . import styling

T = SocketType
SINGLE_TYPE_ID = "qnodes.style_single"
CATEGORIZED_TYPE_ID = "qnodes.style_categorized"
GRADUATED_TYPE_ID = "qnodes.style_graduated"
RASTER_TYPE_ID = "qnodes.style_raster"
SIMPLE_LABELS_TYPE_ID = "qnodes.labels_simple"
QUICK_STYLE_TYPES = (
    SINGLE_TYPE_ID,
    CATEGORIZED_TYPE_ID,
    GRADUATED_TYPE_ID,
    RASTER_TYPE_ID,
    SIMPLE_LABELS_TYPE_ID,
)

RANDOM_COLOURS = "Random colours"
MAX_CATEGORIES = 1000
METHODS = {
    "Equal interval": QgsClassificationEqualInterval,
    "Quantile (equal count)": QgsClassificationQuantile,
    "Natural breaks (Jenks)": QgsClassificationJenks,
    "Pretty breaks": QgsClassificationPrettyBreaks,
    "Standard deviation": QgsClassificationStandardDeviation,
}
RASTER_MODES = ["Smooth", "Classes"]


def ramp_names() -> list[str]:
    try:
        names = list(QgsStyle.defaultStyle().colorRampNames())
    except Exception:  # no style database (tests without a profile)
        names = []
    return names or ["Viridis"]


def color_ramp(name: str, invert: bool = False):
    """A colour ramp from the user's style by name (a plain blue–red gradient if it is missing)."""
    ramp = None
    try:
        ramp = QgsStyle.defaultStyle().colorRamp(name)
    except Exception:
        ramp = None
    if ramp is None:
        ramp = QgsGradientColorRamp(QColor("#2b83ba"), QColor("#d7191c"))
    if invert:
        ramp.invert()
    return ramp


def _vector(inp: dict[str, Any]) -> QgsVectorLayer:
    layer = inp.get("layer")
    if not isinstance(layer, QgsVectorLayer):
        raise TypeError("connect a vector layer")
    if not layer.isSpatial():
        raise ValueError("this layer has no geometry, so there is nothing to draw")
    return layer


def _colour(value: Any, default: str) -> QColor:
    c = QColor(value) if isinstance(value, str) and value else QColor(default)
    return c if c.isValid() else QColor(default)


def _number(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def base_symbol(layer: QgsVectorLayer, inp: dict[str, Any], fill: QColor | None = None) -> QgsSymbol:
    """A simple symbol for the layer's geometry: fill (or line) colour, outline, width, size, opacity."""
    symbol = QgsSymbol.defaultSymbol(layer.geometryType())
    if symbol is None:
        raise ValueError("this layer has no geometry, so there is nothing to draw")
    colour = fill if fill is not None else _colour(inp.get("colour"), "#3a86c8")
    outline = _colour(inp.get("outline"), "#232323")
    width = max(0.0, _number(inp.get("width"), 0.26))
    symbol.setColor(colour)
    if isinstance(symbol, QgsLineSymbol):
        symbol.setWidth(width)  # a line has no outline: the width is the line's
    else:
        if isinstance(symbol, QgsMarkerSymbol):
            symbol.setSize(max(0.0, _number(inp.get("size"), 2.0)))
        for i in range(symbol.symbolLayerCount()):
            sl = symbol.symbolLayer(i)
            if hasattr(sl, "setStrokeColor"):
                sl.setStrokeColor(outline)
            if hasattr(sl, "setStrokeWidth"):
                sl.setStrokeWidth(width)
    symbol.setOpacity(min(100.0, max(0.0, _number(inp.get("opacity"), 100.0))) / 100.0)
    return symbol


def _finish(layer, renderer) -> dict[str, Any]:
    out = styling.styled_copy(layer)
    out.setRenderer(renderer)
    styling.mark_styled(out, styling.SYMBOLOGY)
    return {"layer": out}


# ---- computes ------------------------------------------------------------------------------


def _single(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    layer = _vector(inp)
    return _finish(layer, QgsSingleSymbolRenderer(base_symbol(layer, inp)))


def _is_null(v: Any) -> bool:
    return v is None or (hasattr(v, "isNull") and v.isNull())


def _sort_key(v: Any):
    if _is_null(v):
        return (2, 0, "")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return (0, v, "")
    return (1, 0, str(v))


def hash_colour(value: Any) -> QColor:
    """The same colour for a value every time (preview and full run, every graph)."""
    digest = hashlib.blake2b(str(value).encode(), digest_size=4).digest()
    hue = int.from_bytes(digest[:2], "big") % 360
    return QColor.fromHsv(hue, 150 + digest[2] % 80, 170 + digest[3] % 70)


def _categorized(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    layer = _vector(inp)
    field = inp.get("field") or ""
    index = layer.fields().lookupField(field)
    if index < 0:
        raise ValueError(f"the layer has no field '{field}'")
    values = sorted(layer.uniqueValues(index), key=_sort_key)
    if len(values) > MAX_CATEGORIES:
        raise ValueError(
            f"'{field}' has {len(values)} different values; categories work up to {MAX_CATEGORIES}. "
            "Use Graduated for numbers, or a field with fewer values."
        )
    ramp_name = inp.get("colours") or RANDOM_COLOURS
    ramp = None if ramp_name == RANDOM_COLOURS else color_ramp(ramp_name, bool(inp.get("invert")))
    categories = []
    for i, value in enumerate(values):
        if ramp is None:
            colour = hash_colour(value)
        else:
            colour = ramp.color(i / (len(values) - 1) if len(values) > 1 else 0.5)
        symbol = base_symbol(layer, inp, fill=colour)
        label = "(no value)" if _is_null(value) else str(value)
        categories.append(QgsRendererCategory(None if _is_null(value) else value, symbol, label))
    renderer = QgsCategorizedSymbolRenderer(field, categories)
    return _finish(layer, renderer)


def _graduated(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    layer = _vector(inp)
    field = inp.get("field") or ""
    index = layer.fields().lookupField(field)
    if index < 0:
        raise ValueError(f"the layer has no field '{field}'")
    if not layer.fields().at(index).isNumeric():
        raise ValueError(f"'{field}' is not a number field; use Categorized for text")
    classes = max(1, min(50, int(_number(inp.get("classes"), 5))))
    method_name = inp.get("method") or "Equal interval"
    renderer = QgsGraduatedSymbolRenderer(field)
    renderer.setSourceSymbol(base_symbol(layer, inp, fill=QColor("#888888")))
    renderer.setClassificationMethod(METHODS.get(method_name, QgsClassificationEqualInterval)())
    renderer.updateClasses(layer, classes)
    renderer.updateColorRamp(color_ramp(inp.get("colours") or "Viridis", bool(inp.get("invert"))))
    return _finish(layer, renderer)


def _qgis_enum(scoped: str, name: str, legacy_owner):
    """Qgis.<scoped>.<name> (QGIS 3.30+ and 4), else the old <legacy_owner>.<name>."""
    from qgis.core import Qgis

    group = getattr(Qgis, scoped, None)
    value = getattr(group, name, None) if group is not None else None
    return value if value is not None else getattr(legacy_owner, name)


def _interpolation(classes: bool):
    """Discrete colours (classes) or a smooth ramp; Qgis.ShaderInterpolationMethod from QGIS 3.30."""
    from qgis.core import Qgis

    group = getattr(Qgis, "ShaderInterpolationMethod", None)
    if group is not None:
        return group.Discrete if classes else group.Linear
    return QgsColorRampShader.Discrete if classes else QgsColorRampShader.Interpolated


def _band_range(layer: QgsRasterLayer, band: int) -> tuple[float, float]:
    flags = _qgis_enum("RasterBandStatistic", "Min", QgsRasterBandStats) | _qgis_enum(
        "RasterBandStatistic", "Max", QgsRasterBandStats
    )
    with warnings.catch_warnings():
        # PyQGIS 3.40+ warns while choosing between the int and the flags overload,
        # even when given the flags; the call is right on every version.
        warnings.simplefilter("ignore", DeprecationWarning)
        stats = layer.dataProvider().bandStatistics(band, flags, layer.extent(), 0)
    return stats.minimumValue, stats.maximumValue


def _raster(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    layer = inp.get("layer")
    if not isinstance(layer, QgsRasterLayer):
        raise TypeError("connect a raster layer")
    band = int(_number(inp.get("band"), 1))
    if not 1 <= band <= layer.bandCount():
        raise ValueError(f"the raster has no band {band} (it has {layer.bandCount()})")
    lo, hi = _band_range(layer, band)
    if inp.get("minimum") is not None:
        lo = _number(inp["minimum"], lo)
    if inp.get("maximum") is not None:
        hi = _number(inp["maximum"], hi)
    if hi <= lo:
        hi = lo + 1.0
    out = styling.styled_copy(layer)
    classes = inp.get("mode") == "Classes"
    count = max(2, min(50, int(_number(inp.get("classes"), 5))))
    function = QgsColorRampShader(lo, hi)
    function.setSourceColorRamp(color_ramp(inp.get("colours") or "Viridis", bool(inp.get("invert"))))
    function.setColorRampType(_interpolation(classes))
    function.setClassificationMode(
        _qgis_enum(
            "ShaderClassificationMethod", "EqualInterval" if classes else "Continuous", QgsColorRampShader
        )
    )
    function.classifyColorRamp(count if classes else 0, band, out.extent(), out.dataProvider())
    shader = QgsRasterShader(lo, hi)
    shader.setRasterShaderFunction(function)
    renderer = QgsSingleBandPseudoColorRenderer(out.dataProvider(), band, shader)
    renderer.setClassificationMin(lo)
    renderer.setClassificationMax(hi)
    renderer.setOpacity(min(100.0, max(0.0, _number(inp.get("opacity"), 100.0))) / 100.0)
    out.setRenderer(renderer)
    styling.mark_styled(out, styling.SYMBOLOGY)
    return {"layer": out}


def _placement(layer: QgsVectorLayer):
    from qgis.core import QgsWkbTypes

    kind = QgsWkbTypes.geometryType(layer.wkbType())
    kind = int(getattr(kind, "value", kind))  # 0 point, 1 line, 2 polygon
    name = {1: "Line", 2: "OverPoint"}.get(kind, "AroundPoint")
    try:
        from qgis.core import Qgis

        return getattr(Qgis.LabelPlacement, name)
    except AttributeError:
        return getattr(QgsPalLayerSettings, name)


def _simple_labels(ctx: NodeContext, inp: dict[str, Any]) -> dict[str, Any]:
    layer = _vector(inp)
    field = inp.get("field") or ""
    if layer.fields().lookupField(field) < 0:
        raise ValueError(f"the layer has no field '{field}'")
    settings = QgsPalLayerSettings()
    settings.fieldName = field
    settings.isExpression = False
    settings.placement = _placement(layer)
    fmt = QgsTextFormat()
    fmt.setSize(max(1.0, _number(inp.get("size"), 10.0)))
    fmt.setColor(_colour(inp.get("colour"), "#000000"))
    buffer = QgsTextBufferSettings()
    buffer.setEnabled(bool(inp.get("buffer", True)))
    buffer.setSize(1.0)
    buffer.setColor(_colour(inp.get("buffer_colour"), "#ffffff"))
    fmt.setBuffer(buffer)
    settings.setFormat(fmt)
    out = styling.styled_copy(layer)
    out.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    out.setLabelsEnabled(True)
    styling.mark_styled(out, styling.LABELING)
    return {"layer": out}


# ---- registration --------------------------------------------------------------------------


def _layer_in(stype: SocketType = T.VECTOR) -> SocketDef:
    return SocketDef("layer", stype)


def _colour_in(name: str, label: str, default: str, advanced: bool = False) -> SocketDef:
    meta: dict[str, Any] = {"widget": "color"}
    if advanced:
        meta["advanced"] = True
    return SocketDef(name, T.STRING, label=label, default=default, meta=meta)


def _symbol_inputs(with_colour: bool = True, advanced: bool = False) -> list[SocketDef]:
    adv = {"advanced": True} if advanced else {}
    out = [_colour_in("colour", "Colour", "#ff3a86c8")] if with_colour else []
    out += [
        _colour_in("outline", "Outline colour", "#ff232323", advanced),
        SocketDef(
            "width", T.NUMBER, label="Outline / line width (mm)", default=0.26, meta={"min": 0.0, **adv}
        ),
        SocketDef("size", T.NUMBER, label="Point size (mm)", default=2.0, meta={"min": 0.0, **adv}),
        SocketDef(
            "opacity", T.NUMBER, label="Opacity (%)", default=100.0, meta={"min": 0.0, "max": 100.0, **adv}
        ),
    ]
    return out


def _out(stype: SocketType = T.VECTOR) -> list[SocketDef]:
    return [SocketDef("layer", stype)]


def register(registry: NodeRegistry) -> None:
    ramps = ramp_names()
    default_ramp = "Viridis" if "Viridis" in ramps else ramps[0]
    field = {"widget": "field", "parent": "layer"}
    registry.register(
        NodeType(
            id=SINGLE_TYPE_ID,
            label="Single colour",
            category="Style",
            description="Draw every feature the same: colour, outline, line width, point size, opacity.",
            inputs=[_layer_in(), *_symbol_inputs()],
            outputs=_out(),
            compute=_single,
        )
    )
    registry.register(
        NodeType(
            id=CATEGORIZED_TYPE_ID,
            label="Categorized",
            category="Style",
            description=(
                "A colour per value of a field (e.g. land use types). Classes come from the data that "
                "arrives, so a full run has a class for every value. 'Random colours' gives each value "
                "the same colour every time."
            ),
            inputs=[
                _layer_in(),
                SocketDef("field", T.STRING, label="Field", meta=dict(field)),
                SocketDef(
                    "colours",
                    T.STRING,
                    label="Colours",
                    default=RANDOM_COLOURS,
                    meta={"choices": [RANDOM_COLOURS, *ramps]},
                ),
                SocketDef("invert", T.BOOL, label="Invert colours", default=False, meta={"advanced": True}),
                *_symbol_inputs(with_colour=False, advanced=True),
            ],
            outputs=_out(),
            compute=_categorized,
        )
    )
    registry.register(
        NodeType(
            id=GRADUATED_TYPE_ID,
            label="Graduated",
            category="Style",
            description=(
                "Colours by number ranges of a field (e.g. population). Classes are computed from the data "
                "that arrives: the preview sample in previews, all data in a full run."
            ),
            inputs=[
                _layer_in(),
                SocketDef("field", T.STRING, label="Field", meta={**field, "field_type": 0}),
                SocketDef("classes", T.INTEGER, label="Classes", default=5, meta={"min": 1, "max": 50}),
                SocketDef(
                    "method",
                    T.STRING,
                    label="Method",
                    default="Equal interval",
                    meta={"choices": list(METHODS)},
                ),
                SocketDef(
                    "colours", T.STRING, label="Colours", default=default_ramp, meta={"choices": ramps}
                ),
                SocketDef("invert", T.BOOL, label="Invert colours", default=False, meta={"advanced": True}),
                *_symbol_inputs(with_colour=False, advanced=True),
            ],
            outputs=_out(),
            compute=_graduated,
        )
    )
    registry.register(
        NodeType(
            id=RASTER_TYPE_ID,
            label="Raster colours",
            category="Style",
            description=(
                "Colour one raster band with a colour ramp (e.g. elevation, NDVI). Without minimum and "
                "maximum the band's range in the arriving data is used."
            ),
            inputs=[
                _layer_in(T.RASTER),
                SocketDef(
                    "band", T.INTEGER, label="Band", default=1, meta={"widget": "band", "parent": "layer"}
                ),
                SocketDef(
                    "colours", T.STRING, label="Colours", default=default_ramp, meta={"choices": ramps}
                ),
                SocketDef("minimum", T.NUMBER, label="Minimum", optional=True),
                SocketDef("maximum", T.NUMBER, label="Maximum", optional=True),
                SocketDef("mode", T.STRING, label="Mode", default="Smooth", meta={"choices": RASTER_MODES}),
                SocketDef(
                    "classes",
                    T.INTEGER,
                    label="Classes",
                    default=5,
                    meta={"min": 2, "max": 50, "advanced": True},
                ),
                SocketDef("invert", T.BOOL, label="Invert colours", default=False, meta={"advanced": True}),
                SocketDef(
                    "opacity",
                    T.NUMBER,
                    label="Opacity (%)",
                    default=100.0,
                    meta={"min": 0.0, "max": 100.0, "advanced": True},
                ),
            ],
            outputs=_out(T.RASTER),
            compute=_raster,
        )
    )
    registry.register(
        NodeType(
            id=SIMPLE_LABELS_TYPE_ID,
            label="Simple labels",
            category="Style",
            description="Label features with a field: text size, colour and a halo (buffer) for readability.",
            inputs=[
                _layer_in(),
                SocketDef("field", T.STRING, label="Field", meta=dict(field)),
                SocketDef("size", T.NUMBER, label="Size (pt)", default=10.0, meta={"min": 1.0}),
                _colour_in("colour", "Colour", "#ff000000"),
                SocketDef("buffer", T.BOOL, label="Halo", default=True),
                _colour_in("buffer_colour", "Halo colour", "#ffffffff", advanced=True),
            ],
            outputs=_out(),
            compute=_simple_labels,
        )
    )
