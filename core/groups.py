"""Groups of the add-node search: by kind of data, then by topic.

Processing algorithms are grouped by their Processing group across providers
(GDAL's and QGIS's "Raster analysis" are one group); the provider stays visible
next to each node. QNodes' own nodes and external tools get groups of their own.
"""

from __future__ import annotations

FAVOURITES = "Favourites"
INPUT_OUTPUT = "Input & output"
VECTOR = "Vector"
RASTER = "Raster"
POINT_CLOUD = "Point cloud"
MESH = "Mesh"
STYLE = "Style"
NODE_GROUPS = "Node groups"
UTILITIES = "Utilities"
EXTERNAL = "External tools"
OTHER = "Other tools"

# Top groups in the order they are listed.
ORDER = [
    FAVOURITES,
    NODE_GROUPS,
    INPUT_OUTPUT,
    VECTOR,
    RASTER,
    POINT_CLOUD,
    MESH,
    STYLE,
    UTILITIES,
    EXTERNAL,
    OTHER,
]

# Processing groups that do not start with their kind of data.
_PROCESSING_TOP = {
    "check geometry": VECTOR,
    "fix geometry": VECTOR,
    "network analysis": VECTOR,
    "cartography": VECTOR,
    "interpolation": RASTER,
    "3d tiles": POINT_CLOUD,
}

PROCESSING_PREFIX = "Processing / "


def group_of(category: str) -> tuple[str, str]:
    """(top group, sub group) for a node type's category. The sub group may be ""."""
    if category.startswith(PROCESSING_PREFIX):
        parts = category[len(PROCESSING_PREFIX) :].split(" / ", 1)
        group = parts[1] if len(parts) == 2 else parts[0]
        low = group.lower()
        for prefix, top in (
            ("vector", VECTOR),
            ("raster", RASTER),
            ("point cloud", POINT_CLOUD),
            ("mesh", MESH),
        ):
            if low.startswith(prefix):
                return top, group
        return _PROCESSING_TOP.get(low, OTHER), group
    if category == "Group":  # the node groups of this graph file
        return NODE_GROUPS, ""
    if category == "Group / Library":  # saved groups, offered in every graph
        return NODE_GROUPS, "Library"
    if category.startswith("Input / "):
        return INPUT_OUTPUT, category.removeprefix("Input / ").replace("Value", "Values")
    if category == "Output":
        return INPUT_OUTPUT, "Output"
    if category == "Style" or category.startswith("Style / "):
        return STYLE, category.removeprefix("Style").removeprefix(" / ")
    if category.startswith("Utilities"):
        return UTILITIES, category.removeprefix("Utilities").removeprefix(" / ")
    return EXTERNAL, category  # node packs: "Remote Sensing / SNAP", ...


def provider_of(category: str) -> str:
    """The Processing provider ("GDAL", "QGIS (native c++)"), else ""."""
    if not category.startswith(PROCESSING_PREFIX):
        return ""
    parts = category[len(PROCESSING_PREFIX) :].split(" / ", 1)
    return parts[0] if len(parts) == 2 else ""


def top_rank(top: str) -> int:
    return ORDER.index(top) if top in ORDER else len(ORDER)
