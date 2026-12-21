"""Export settings made in QGIS's own "Save as" dialogs, stored in the Export node.

The dialogs (ui/export_editor.py) are read into a plain dict that goes into
the graph file, and the Export node writes with it on every full run:

- vector: QgsVectorFileWriter with the dialog's format, CRS, encoding, fields
  (and their export names), geometry type, extent and GDAL options;
- raster (raw data): GDAL with the dialog's format, CRS, extent, resolution,
  no-data, creation options and pyramids.

The dialogs open on the data that reached the node in the last run, which may
be a preview sample. Settings that only describe that sample (its extent, a
resolution equal to the original) are not stored, so a full run exports all data.
"""

from __future__ import annotations

import os
from typing import Any

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCoordinateTransformContext,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorFileWriter,
    QgsVectorLayer,
)

from ..core.registry import NodeContext
from . import runtime

VECTOR, RASTER = "vector", "raster"


# ---- small helpers ---------------------------------------------------------------------------


def crs_text(crs: QgsCoordinateReferenceSystem | None) -> str:
    if crs is None or not crs.isValid():
        return ""
    return crs.authid() or crs.toWkt()


def _crs(text: str) -> QgsCoordinateReferenceSystem:
    crs = QgsCoordinateReferenceSystem(text) if text else QgsCoordinateReferenceSystem()
    if text and not crs.isValid():
        crs = QgsCoordinateReferenceSystem.fromWkt(text)
    return crs


def _rect(r: QgsRectangle) -> list[float]:
    return [r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum()]


def _same_rect(a: QgsRectangle, b: QgsRectangle) -> bool:
    size = max(a.width(), a.height(), b.width(), b.height(), 1e-12)
    return all(abs(x - y) <= 1e-6 * size for x, y in zip(_rect(a), _rect(b)))


def driver_name(driver: str) -> str:
    """GDAL's long name of a driver ("GeoPackage", "ESRI Shapefile", "GeoTIFF")."""
    try:
        from osgeo import gdal

        d = gdal.GetDriverByName(driver)
        return d.LongName if d is not None else driver
    except Exception:  # pragma: no cover
        return driver


def driver_extension(kind: str, driver: str) -> str:
    """The usual file ending of a driver, with the dot ("" if it has none)."""
    if kind == VECTOR:
        meta = QgsVectorFileWriter.MetaData()
        if QgsVectorFileWriter.driverMetadata(driver, meta) and meta.ext:
            return "." + meta.ext
    try:
        from osgeo import gdal

        d = gdal.GetDriverByName(driver)
        ext = (d.GetMetadataItem("DMD_EXTENSION") or "").split(" ")[0] if d is not None else ""
        if not ext and d is not None:
            ext = (d.GetMetadataItem("DMD_EXTENSIONS") or "").split(" ")[0]
        return "." + ext if ext else ""
    except Exception:  # pragma: no cover
        return ""


def summary(settings: dict[str, Any]) -> str:
    """What the node face shows: format · file · CRS."""
    if not settings:
        return ""
    parts = [driver_name(settings.get("driver", ""))]
    if settings.get("path"):
        parts.append(os.path.basename(settings["path"]))
    crs = settings.get("crs", "")
    if crs:
        parts.append(crs if len(crs) < 20 else "custom CRS")
    return " · ".join(p for p in parts if p)


def target_path(path: str, settings: dict[str, Any]) -> str:
    """The file to write: the Path field (or the dialog's file) with the format's ending."""
    path = path or settings.get("path", "")
    if not path:
        raise ValueError("Choose where to save: open Export settings or set Path")
    ext = driver_extension(settings["kind"], settings["driver"])
    stem, current = os.path.splitext(path)
    if not ext or current.lower() == ext.lower():
        return path
    if settings["driver"] == "GTiff" and current.lower() == ".tiff":
        return path
    known = current and (
        QgsVectorFileWriter.driverForExtension(current.lstrip("."))
        or _raster_driver_for_extension(current.lstrip("."))
    )
    return (stem if known else path) + ext


def _raster_driver_for_extension(ext: str) -> str:
    from qgis.core import QgsRasterFileWriter

    return QgsRasterFileWriter.driverForExtension(ext)


def _wkb_type(value: int):
    try:
        from qgis.core import Qgis

        return Qgis.WkbType(value)
    except (AttributeError, TypeError, ValueError):
        from qgis.core import QgsWkbTypes

        return QgsWkbTypes.Type(value)


def _int(value: Any) -> int:
    return int(getattr(value, "value", value))


# ---- reading the dialogs -----------------------------------------------------------------------


def from_vector_dialog(dialog, layer: QgsVectorLayer) -> dict[str, Any]:
    """The settings of an accepted QgsVectorLayerSaveAsDialog opened on `layer`."""
    fields = layer.fields()
    selected = list(dialog.selectedAttributes())
    names = [fields.at(i).name() for i in selected]
    export_names = list(dialog.attributesExportNames()) if hasattr(dialog, "attributesExportNames") else []
    if len(export_names) == fields.count():  # one per field of the layer: keep those of the chosen fields
        export_names = [export_names[i] for i in selected]
    elif len(export_names) != len(selected):
        export_names = []
    settings: dict[str, Any] = {
        "kind": VECTOR,
        "driver": dialog.format(),
        "path": dialog.fileName(),
        "layer_name": dialog.layerName(),
        "encoding": dialog.encoding(),
        "crs": crs_text(dialog.crs()),
        # All fields, unrenamed: store nothing, so fields added later are exported too.
        "fields": None if names == [f.name() for f in fields] and export_names in ([], names) else names,
        "export_names": export_names if export_names and export_names != names else [],
        "datasource_options": list(dialog.datasourceOptions()),
        "layer_options": list(dialog.layerOptions()),
        "automatic_geometry": bool(dialog.automaticGeometryType()),
        "geometry_type": _int(dialog.geometryType()),
        "force_multi": bool(dialog.forceMulti()),
        "include_z": bool(dialog.includeZ()),
        "extent": _rect(dialog.filterExtent()) if dialog.hasFilterExtent() else None,
    }
    settings["summary"] = summary(settings)
    return settings


def _creation_options(dialog) -> list[str]:
    """creationOptions() since QGIS 3.44; createOptions() before."""
    getter = getattr(dialog, "creationOptions", None) or dialog.createOptions
    return getter()


def from_raster_dialog(dialog, layer: QgsRasterLayer) -> dict[str, Any]:
    """The settings of an accepted QgsRasterLayerSaveAsDialog (raw data mode) on `layer`."""
    out_crs = dialog.outputCrs()
    settings: dict[str, Any] = {
        "kind": RASTER,
        "driver": dialog.outputFormat(),
        "path": dialog.outputFileName(),
        "layer_name": dialog.outputLayerName() if hasattr(dialog, "outputLayerName") else "",
        "crs": crs_text(out_crs) if out_crs.isValid() and out_crs != layer.crs() else "",
        "creation_options": list(_creation_options(dialog)),
        "extent": None,
        "resolution": None,
        "nodata": [[r.min(), r.max()] for r in dialog.noData()],
        "pyramids": [],
        "pyramids_method": "",
    }
    # The layer's own extent and resolution (maybe of a preview sample) mean "all of it, as is".
    source_extent = layer.extent()
    if out_crs.isValid() and out_crs != layer.crs():
        source_extent = QgsCoordinateTransform(
            layer.crs(), out_crs, QgsCoordinateTransformContext()
        ).transformBoundingBox(source_extent)
    if not _same_rect(dialog.outputRectangle(), source_extent):
        settings["extent"] = _rect(dialog.outputRectangle())
    res = (dialog.xResolution(), dialog.yResolution())
    original = (layer.rasterUnitsPerPixelX(), layer.rasterUnitsPerPixelY())
    reprojected = bool(settings["crs"])
    if reprojected or any(abs(a - b) > 1e-9 * max(abs(b), 1e-12) for a, b in zip(res, original)):
        settings["resolution"] = [abs(res[0]), abs(res[1])]
    if _int(dialog.buildPyramidsFlag()) != 0:  # 0: no pyramids
        settings["pyramids"] = [int(level) for level in dialog.pyramidsList()]
        settings["pyramids_method"] = dialog.pyramidsResamplingMethod()
    settings["summary"] = summary(settings)
    return settings


# ---- writing -----------------------------------------------------------------------------------


def check_kind(settings: dict[str, Any], layer) -> None:
    kind = RASTER if isinstance(layer, QgsRasterLayer) else VECTOR
    if settings.get("kind") != kind:
        raise ValueError(
            f"The export settings are for a {settings.get('kind')} layer, but a {kind} layer arrives. "
            "Open Export settings again, or clear them."
        )


def write_vector(
    layer: QgsVectorLayer, path: str, settings: dict[str, Any], ctx: NodeContext, name: str
) -> str:
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = settings["driver"]
    options.layerName = settings.get("layer_name") or name
    options.fileEncoding = settings.get("encoding") or "UTF-8"
    options.datasourceOptions = list(settings.get("datasource_options") or [])
    options.layerOptions = list(settings.get("layer_options") or [])
    options.forceMulti = bool(settings.get("force_multi"))
    options.includeZ = bool(settings.get("include_z"))
    options.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteFile
    if not settings.get("automatic_geometry", True):
        options.overrideGeometryType = _wkb_type(int(settings.get("geometry_type", 0)))
    transform_context = ctx.resources.get(runtime.TRANSFORM_KEY) or QgsCoordinateTransformContext()
    dest = _crs(settings.get("crs", ""))
    if dest.isValid() and dest != layer.crs():
        options.ct = QgsCoordinateTransform(layer.crs(), dest, transform_context)
    fields = layer.fields()
    if settings.get("fields") is not None:
        missing = [n for n in settings["fields"] if fields.lookupField(n) < 0]
        if missing:
            raise ValueError(
                f"fields chosen in the export settings are no longer in the data: {', '.join(missing)}. "
                "Open Export settings again."
            )
        options.attributes = [fields.lookupField(n) for n in settings["fields"]]
        if settings.get("export_names") and hasattr(options, "attributesExportNames"):
            options.attributesExportNames = list(settings["export_names"])
    else:
        options.attributes = list(range(fields.count()))
    if settings.get("extent"):
        options.filterExtent = QgsRectangle(*settings["extent"])
    if ctx.feedback is not None:
        options.feedback = ctx.feedback
    result = QgsVectorFileWriter.writeAsVectorFormatV3(layer, path, transform_context, options)
    error, message = result[0], result[1]
    if error != QgsVectorFileWriter.WriterError.NoError:
        if ctx.is_canceled():
            raise RuntimeError("canceled")
        raise RuntimeError(f"could not write {os.path.basename(path)}: {message or error}")
    new_name = result[2] if len(result) > 2 and result[2] else path
    return new_name


def write_raster(
    layer: QgsRasterLayer, path: str, settings: dict[str, Any], ctx: NodeContext, name: str = ""
) -> str:
    from osgeo import gdal

    if layer.providerType() != "gdal":
        raise RuntimeError(f"cannot export a raster from '{layer.providerType()}' with GDAL")

    def progress(done, _message, _data):
        if ctx.feedback is not None:
            ctx.feedback.setProgress(100.0 * done)
        return 0 if ctx.is_canceled() else 1

    source: Any = layer.source()
    warp: dict[str, Any] = {}
    if settings.get("crs"):
        warp["dstSRS"] = _crs(settings["crs"]).toWkt()
    if settings.get("extent"):
        warp["outputBounds"] = tuple(settings["extent"])
    if settings.get("resolution"):
        warp["xRes"], warp["yRes"] = settings["resolution"]
    nodata = settings.get("nodata") or []
    if nodata:
        warp["dstNodata"] = nodata[0][0]
    gdal.ErrorReset()
    if warp:  # reproject / clip / resample on the fly, then write with the chosen format
        source = gdal.Warp("", source, options=gdal.WarpOptions(format="VRT", **warp))
        if source is None:
            raise RuntimeError(f"could not prepare the raster: {gdal.GetLastErrorMsg() or 'GDAL error'}")
    creation = list(settings.get("creation_options") or [])
    table = settings.get("layer_name") or name
    if (
        settings["driver"] == "GPKG"
        and table
        and not any(o.upper().startswith("RASTER_TABLE=") for o in creation)
    ):
        creation.append(f"RASTER_TABLE={table}")  # else the table is named after the staging file
    options = gdal.TranslateOptions(
        format=settings["driver"],
        creationOptions=creation,
        noData=nodata[0][0] if nodata and not warp else None,
        callback=progress,
    )
    ds = gdal.Translate(path, source, options=options)
    if ds is None:
        if ctx.is_canceled():
            raise RuntimeError("canceled")
        raise RuntimeError(
            f"could not write {os.path.basename(path)}: {gdal.GetLastErrorMsg() or 'GDAL error'}"
        )
    levels = settings.get("pyramids") or []
    if levels and settings["driver"] != "COG":  # COG makes its own overviews
        method = (settings.get("pyramids_method") or "NEAREST").upper()
        try:
            ds.BuildOverviews(method, levels, callback=progress)
        except RuntimeError as exc:
            if ctx.feedback is not None:
                ctx.feedback.pushInfo(f"pyramids not built: {exc}")
    ds = None  # closes and finishes the file
    return path
