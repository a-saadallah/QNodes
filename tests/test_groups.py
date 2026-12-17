from qnodes.core import groups


def test_processing_groups_by_kind_of_data_across_providers():
    assert groups.group_of("Processing / GDAL / Raster analysis") == ("Raster", "Raster analysis")
    assert groups.group_of("Processing / QGIS (native c++) / Raster analysis") == (
        "Raster",
        "Raster analysis",
    )
    assert groups.group_of("Processing / QGIS (native c++) / Vector geometry") == (
        "Vector",
        "Vector geometry",
    )
    assert groups.group_of("Processing / QGIS (PDAL) / Point cloud extraction")[0] == "Point cloud"
    assert groups.group_of("Processing / QGIS (native c++) / Mesh") == ("Mesh", "Mesh")
    assert groups.group_of("Processing / QGIS (native c++) / Fix geometry") == ("Vector", "Fix geometry")
    assert groups.group_of("Processing / QGIS / Interpolation") == ("Raster", "Interpolation")
    assert groups.group_of("Processing / QGIS (native c++) / Database") == ("Other tools", "Database")
    assert groups.provider_of("Processing / GDAL / Raster analysis") == "GDAL"


def test_own_nodes_and_external_tools():
    assert groups.group_of("Input / Layers") == ("Input & output", "Layers")
    assert groups.group_of("Input / Value") == ("Input & output", "Values")
    assert groups.group_of("Output") == ("Input & output", "Output")
    assert groups.group_of("Style") == ("Style", "")
    assert groups.group_of("Utilities / Math") == ("Utilities", "Math")
    assert groups.group_of("Remote Sensing / SNAP") == ("External tools", "Remote Sensing / SNAP")
    assert groups.provider_of("Style") == ""


def test_group_order():
    tops = ["Other tools", "Raster", "Input & output", "External tools", "Vector", "Favourites"]
    assert sorted(tops, key=groups.top_rank) == [
        "Favourites",
        "Input & output",
        "Vector",
        "Raster",
        "External tools",
        "Other tools",
    ]
