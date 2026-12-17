"""Styles and labels that travel with a layer through the graph.

A style is stored in a node as QGIS style XML (what a .qml file holds), limited
to the visual categories below. Style and Labels nodes put it on a copy of
their input layer (never on the input itself: that object may be a cached
result of the node before). The Viewer shows the layer with that style, and
the Export node writes it next to (or into) the exported file.

Which categories the graph has set is recorded on the layer (STYLE_PROPERTY),
so the Viewer knows what it may take over from the user's own styling of the
previous preview layer.
"""

from __future__ import annotations

import os
import re
from typing import Any

from qgis.core import (
    QgsMapLayer,
    QgsRasterLayer,
    QgsReadWriteContext,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtXml import QDomDocument

STYLE_PROPERTY = "qnodes/style_categories"  # int: the style categories set by Style/Labels nodes


def _category(name: str):
    scoped = getattr(QgsMapLayer, "StyleCategory", None)
    value = getattr(scoped, name, None) if scoped is not None else None
    return value if value is not None else getattr(QgsMapLayer, name)


def _int(flags) -> int:
    return int(getattr(flags, "value", flags))


def _flags(value: int):
    """An int back into QGIS's StyleCategories flags (Qt5 and Qt6)."""
    all_flags = _category("AllStyleCategories")
    try:
        return type(all_flags)(value)
    except TypeError:
        result = None
        for name in CATEGORY_NAMES:
            cat = _category(name)
            if value & _int(cat):
                result = cat if result is None else result | cat
        return result if result is not None else _category("Symbology") & ~_category("Symbology")


CATEGORY_NAMES = ("Symbology", "Symbology3D", "Labeling", "Diagrams", "Rendering")
SYMBOLOGY = _int(_category("Symbology")) | _int(_category("Symbology3D"))
SYMBOLOGY |= _int(_category("Diagrams")) | _int(_category("Rendering"))
LABELING = _int(_category("Labeling"))
VISUAL = SYMBOLOGY | LABELING


def style_xml(layer: QgsMapLayer, categories: int) -> str:
    doc = QDomDocument()
    error = layer.exportNamedStyle(doc, QgsReadWriteContext(), _flags(categories))
    if error:
        raise RuntimeError(f"could not read the style: {error}")
    return doc.toString()


def labels_enabled(xml: str) -> bool:
    return bool(re.search(r'<qgis\b[^>]*\blabelsEnabled="1"', xml or ""))


def apply_style(layer: QgsMapLayer, xml: str, categories: int) -> None:
    """Put `xml` (style categories `categories`) on `layer` and record that the graph set them."""
    doc = QDomDocument()
    parsed = doc.setContent(xml)
    if not (parsed[0] if isinstance(parsed, tuple) else parsed):
        raise ValueError("the stored style is not valid style XML")
    ok, error = layer.importNamedStyle(doc, _flags(categories))
    if not ok:
        raise RuntimeError(f"could not apply the style: {error}")
    mark_styled(layer, categories)


def mark_styled(layer: QgsMapLayer, categories: int) -> None:
    """Record that the graph set these style categories on `layer` (Viewer, Export)."""
    layer.setCustomProperty(STYLE_PROPERTY, graph_categories(layer) | categories)
    layer.triggerRepaint()


def graph_categories(layer: QgsMapLayer) -> int:
    try:
        return int(layer.customProperty(STYLE_PROPERTY, 0) or 0)
    except (TypeError, ValueError):
        return 0


def read_style_file(path: str) -> str:
    """A .qml (or .sld for vector layers) file as style XML."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"style file not found: {path}")
    if path.lower().endswith(".sld"):
        probe = QgsVectorLayer("Point?crs=EPSG:4326", "sld", "memory")
        result = probe.loadSldStyle(path)
        ok = result[1] if isinstance(result, tuple) else bool(result)
        if not ok:
            raise RuntimeError(
                f"could not read the SLD file: {result[0] if isinstance(result, tuple) else path}"
            )
        return style_xml(probe, VISUAL)
    with open(path, encoding="utf-8") as f:
        return f.read()


def styled_copy(layer: Any) -> QgsMapLayer:
    """A copy of `layer` that may be restyled (keeps the data and the current style)."""
    if not isinstance(layer, QgsMapLayer):
        raise TypeError(f"expected a layer, got {type(layer).__name__}")
    copy = layer.clone()
    if copy is None or not copy.isValid():
        raise RuntimeError("could not copy the layer")
    copy.setName(layer.name())
    return copy


# ---- the user's own styling of preview layers ------------------------------------------


def _same_kind(old: QgsMapLayer, new: QgsMapLayer) -> bool:
    if type(old) is not type(new):
        return False
    if isinstance(new, QgsVectorLayer):
        return QgsWkbTypes.geometryType(old.wkbType()) == QgsWkbTypes.geometryType(new.wkbType())
    if isinstance(new, QgsRasterLayer):
        return old.bandCount() == new.bandCount()
    return True


def carry_over_style(old: QgsMapLayer | None, new: QgsMapLayer) -> bool:
    """Give a new preview layer the user's own styling of the one it replaces (made in
    QGIS's Layer Styling panel). What a Style or Labels node sets wins, and what a
    node had set on the old layer is not kept (removing a Style node removes its
    look). Skipped when the data changed kind (e.g. points became polygons)."""
    if old is None or not _same_kind(old, new):
        return False
    keep = VISUAL & ~graph_categories(new) & ~graph_categories(old)
    if not keep:
        return False
    graph_set = graph_categories(new)
    apply_style(new, style_xml(old, keep), keep)
    new.setCustomProperty(STYLE_PROPERTY, graph_set)  # what the user styled stays the user's
    return True


# ---- short descriptions for the node face -------------------------------------------------


def summary(layer: QgsMapLayer, categories: int) -> str:
    parts = []
    if categories & SYMBOLOGY:
        parts.append(_symbology_summary(layer))
    if categories & LABELING:
        parts.append(_labels_summary(layer))
    return " · ".join(p for p in parts if p)


def _symbology_summary(layer: QgsMapLayer) -> str:
    renderer = layer.renderer() if hasattr(layer, "renderer") else None
    if renderer is None:
        return "Default"
    kind = renderer.type()
    names = {
        "singleSymbol": "Single symbol",
        "categorizedSymbol": "Categorized",
        "graduatedSymbol": "Graduated",
        "RuleRenderer": "Rule-based",
        "heatmapRenderer": "Heatmap",
        "pointCluster": "Clusters",
        "pointDisplacement": "Displacement",
        "invertedPolygonRenderer": "Inverted polygons",
        "25dRenderer": "2.5 D",
        "nullSymbol": "No symbols",
        "singlebandpseudocolor": "Pseudocolor",
        "singlebandgray": "Grayscale",
        "multibandcolor": "RGB",
        "paletted": "Paletted",
        "hillshade": "Hillshade",
        "contour": "Contours",
    }
    text = names.get(kind, kind)
    attr = getattr(renderer, "classAttribute", None)
    if callable(attr) and attr():
        text += f": {attr()}"
    return text


def _labels_summary(layer: QgsMapLayer) -> str:
    if not isinstance(layer, QgsVectorLayer):
        return ""
    if not layer.labelsEnabled() or layer.labeling() is None:
        return "Labels off"
    labeling = layer.labeling()
    if labeling.type() == "simple":
        settings = labeling.settings()
        return f"Labels: {settings.fieldName}" if settings.fieldName else "Labels"
    return "Rule-based labels"


# ---- export -------------------------------------------------------------------------------


def write_style(styled: QgsMapLayer, path: str) -> str | None:
    """Store the graph's style with an exported file. GeoPackage: as the layer's
    default style inside the file. Other formats: a .qml next to the file, which
    QGIS loads automatically. Returns where it went (None: nothing to write)."""
    categories = graph_categories(styled)
    if not categories:
        return None
    xml = style_xml(styled, categories)
    if path.lower().endswith(".gpkg") and isinstance(styled, QgsVectorLayer):
        written = QgsVectorLayer(path, os.path.splitext(os.path.basename(path))[0], "ogr")
        if written.isValid():
            apply_style(written, xml, categories)
            args = (written.name(), "QNodes", True, "", _flags(categories))
            if hasattr(written, "saveStyleToDatabaseV2"):  # QGIS 3.40+
                results, error = written.saveStyleToDatabaseV2(*args)
                qml_failed = getattr(getattr(QgsMapLayer, "SaveStyleResult", None), "QmlFailed", None)
                failed = qml_failed is not None and bool(_int(results) & _int(qml_failed))
            else:
                error = written.saveStyleToDatabase(*args)
                failed = bool(error)
            del written  # release the file: it is moved into place afterwards
            if failed:
                raise RuntimeError(f"could not save the style in {path}: {error}")
            return path
    qml = os.path.splitext(path)[0] + ".qml"
    with open(qml, "w", encoding="utf-8") as f:
        f.write(xml)
    return qml
