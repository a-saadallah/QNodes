"""Write the WhiteboxTools node pack (whitebox_tools.json) from an installed WhiteboxTools.

    python make_pack.py <path to whitebox_tools[.exe]> [output.json]

Every tool describes its parameters itself (``--toolparameters``), so the pack covers all
of them. Run it again for another WhiteboxTools version; put the result in
``<QGIS profile>/qnodes/nodepacks/whitebox/`` to override the bundled pack.

Plain Python (no QGIS), so it also runs from a terminal.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

PACK_ID = "whitebox"
CONFIG = "whitebox_tools"

# Tools that do not fit a node: they install or launch things, write their results next to
# their input files or into folders, or process whole folders.
SKIP = {
    "InstallWbExtension",
    "LaunchWbRunner",
    "LidarTile",
    "SelectTilesByPolygon",
    "LasToZlidar",
    "ZlidarToLas",
    "AsciiToLas",
    "LasToAscii",
    "LasToShapefile",
    "LasToMultipointShapefile",
    "LidarPointStats",
}
# Tools without an output file that only print a result: their console text is the output.
REPORTS = {"RasterSummaryStats", "ListUniqueValuesRaster", "PrintGeoTiffTags", "RootMeanSquareError"}
# Every other tool without an output file changes its input file (adds attributes, edits
# cells): it gets a copy of the input, and the changed copy is its output.

RASTER_FORMATS = ["tif", "tiff"]
VECTOR_FORMATS = ["shp"]  # WhiteboxTools reads and writes shapefiles
LIDAR_FORMATS = ["las", "laz"]


def run(exe: str, *args: str) -> str:
    return subprocess.run([exe, *args], capture_output=True, text=True, check=True).stdout


def words(camel: str) -> str:
    """FillDepressions -> Fill Depressions; LidarIdwInterpolation -> Lidar Idw Interpolation."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", camel)


def label_of(param: dict, is_output: bool = False) -> str:
    """'Input DEM File' -> 'DEM'; 'Output File' -> 'Output'; 'Fix flat areas?' -> 'Fix flat areas'."""
    text = param["name"].strip().rstrip("?:").strip()
    if "or constant value" in text.lower():  # Add, Subtract, ...: input1 -> "Input 1 (raster or number)"
        key = name_of(param)
        return re.sub(r"(\D)(\d)", r"\1 \2", key).replace("_", " ").capitalize() + " (raster or number)"
    text = re.sub(r"\s+[Ff]ile$", "", text)
    text = re.sub(r"^Input\s+", "", text) or text
    if is_output and text.startswith("Output ") and len(text) > len("Output "):
        text = text[len("Output ") :]
    return text[:1].upper() + text[1:]


def name_of(param: dict) -> str:
    flags = param["flags"]
    long = [f for f in flags if f.startswith("--")]
    return (long[-1] if long else flags[-1]).lstrip("-")


def flag_of(param: dict) -> str:
    long = [f for f in param["flags"] if f.startswith("--")]
    return long[-1] if long else param["flags"][-1]


def kind_of(ptype) -> tuple[str, str]:
    """(role, data kind) of a WhiteboxTools parameter type.
    role: in, out, list, or_number, value; data kind: raster, vector, lidar, csv, ..."""
    if isinstance(ptype, str):
        return "value", ptype
    (role, data), = ptype.items()
    if role == "FileList" and isinstance(data, dict) and "ExistingFile" in data:
        data = data["ExistingFile"]
    if isinstance(data, dict):
        (sub, _geom), = data.items()
        data = {"Vector": "Vector", "RasterAndVector": "RasterAndVector"}.get(sub, sub)
    role = {
        "ExistingFile": "in",
        "NewFile": "out",
        "FileList": "list",
        "ExistingFileOrFloat": "or_number",
        "OptionList": "choice",
        "VectorAttributeField": "field",
    }.get(role, role)
    return role, data


def data_socket(data: str) -> tuple[str, list[str]]:
    return {
        "Raster": ("raster", RASTER_FORMATS),
        "Vector": ("vector", VECTOR_FORMATS),
        "Lidar": ("pointcloud", LIDAR_FORMATS),
        "RasterAndVector": ("any", RASTER_FORMATS + VECTOR_FORMATS),
        "Csv": ("file", ["csv"]),
        "Text": ("file", ["txt"]),
        "Html": ("file", ["html"]),
    }.get(data, ("file", []))


def number(value, cast):
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


def tool_entry(name: str, info: dict) -> dict | None:
    params = info["parameters"]
    toolbox = info.get("toolbox") or "Other"
    inputs: dict[str, dict] = {}
    outputs: dict[str, dict] = {}
    command = [f"--run={name}", "-v"]
    flags_by_name = {}
    for p in params:
        key, flag = name_of(p), flag_of(p)
        flags_by_name[flag] = key
        for f in p["flags"]:
            flags_by_name[f] = key
        role, data = kind_of(p["parameter_type"])
        spec: dict = {"label": label_of(p, role == "out"), "description": p.get("description", "")}
        default = p.get("default_value")
        optional = bool(p.get("optional"))
        if role == "out":
            stype, formats = data_socket(data)
            spec.update(type=stype, format=formats[0] if formats else "dat")
            outputs[key] = spec
        elif role in ("in", "list", "or_number"):
            stype, formats = data_socket(data)
            spec.update(type=stype, format=formats)
            if role == "list":
                spec.update(multi=True, separator=";")
            if role == "or_number":
                spec["accepts"] = ["number", "integer"]
            # A lidar tool without its input processes every file in the working folder.
            spec["optional"] = optional and data != "Lidar"
            inputs[key] = spec
        elif role == "choice":
            spec.update(type="string", choices=list(data), optional=optional)
            spec["default"] = default if default in data else data[0]
            inputs[key] = spec
        elif role == "field":
            field_type, parent_flag = data
            spec.update(type="string", widget="field", parent=parent_flag, optional=optional)
            if default:
                spec["default"] = default
            inputs[key] = spec
        elif data == "Boolean":
            spec.update(type="bool", flag=flag, default=str(default).lower() == "true")
            inputs[key] = spec
        elif data in ("Float", "Integer"):
            cast = float if data == "Float" else int
            spec.update(type="number" if data == "Float" else "integer", optional=optional)
            value = number(default, cast)
            if value is not None:
                spec["default"] = value
            inputs[key] = spec
        elif data == "Directory":
            return None
        else:  # String, StringOrNumber
            spec.update(type="string", optional=optional)
            if default not in (None, ""):
                spec["default"] = default
            inputs[key] = spec
        if role != "value" or data != "Boolean":
            command.append(f"{flag}={{{key}}}")
        else:
            command.append(f"{{{key}}}")
    for spec in inputs.values():  # field pickers name their layer input by its flag
        if spec.get("widget") == "field":
            spec["parent"] = flags_by_name.get(spec["parent"], spec["parent"].lstrip("-"))
    if not outputs:
        if name in REPORTS:
            outputs["report"] = {"type": "string", "label": "Report"}
        else:
            target = next((k for k, s in inputs.items() if s["type"] in ("vector", "raster", "any")), None)
            if target is None:
                return None
            outputs["result"] = {
                "type": inputs[target]["type"] if inputs[target]["type"] != "any" else "vector",
                "label": "Result",
                "copy_of": target,
                "description": "A copy of the input with the tool's changes (your data is never changed).",
            }
    return {
        "id": f"{PACK_ID}.{words(name).lower().replace(' ', '_')}",
        "label": words(name),
        "category": f"WhiteboxTools / {toolbox}",
        "description": info.get("description", "") + f" (WhiteboxTools {name})",
        "inputs": inputs,
        "outputs": outputs,
        "command": " ".join(command),
        "policy": "manual" if toolbox.startswith("LiDAR") else "auto",
    }


def make_pack(exe: str) -> dict:
    version = run(exe, "--version").splitlines()[0].strip()
    tools = []
    for line in run(exe, "--listtools").splitlines():
        m = re.match(r"^(\w+): (.*)$", line.strip())
        if not m or m.group(1) in SKIP:
            continue
        name = m.group(1)
        info = {
            "description": m.group(2).strip(),
            "parameters": json.loads(run(exe, f"--toolparameters={name}"))["parameters"],
            "toolbox": run(exe, f"--toolbox={name}").strip(),
        }
        entry = tool_entry(name, info)
        if entry is not None:
            tools.append(entry)
    return {
        "format": "qnodes-pack",
        "generated_from": version,
        "defaults": {
            "executable": f"{{config.{CONFIG}}}",
            "settings": {
                CONFIG: {
                    "label": "WhiteboxTools folder",
                    "type": "folder",
                    "find": "whitebox_tools",
                    "download": "https://www.whiteboxgeo.com/download-whiteboxtools/",
                    "install": {
                        "windows": "https://www.whiteboxgeo.com/WBT_Windows/WhiteboxTools_win_amd64.zip",
                        "linux": "https://www.whiteboxgeo.com/WBT_Linux/WhiteboxTools_linux_amd64.zip",
                        "macos": "https://www.whiteboxgeo.com/WBT_Darwin/WhiteboxTools_darwin_amd64.zip",
                        "macos-arm64": "https://www.whiteboxgeo.com/WBT_Darwin/WhiteboxTools_darwin_m_series.zip",
                    },
                    "install_size": "about 25 MB",
                    "description": "Easiest: Download and set up. Or the folder you unzipped the WhiteboxTools "
                    "download into (whiteboxgeo.com, free; not the 'Source code' zip from GitHub): QNodes finds "
                    "whitebox_tools.exe inside it.",
                }
            },
            "progress_regex": "(\\d+)%",
            "retry_codes": [101],  # a Rust panic inside WhiteboxTools: happens now and then, runs fine again
            "version": 1,
        },
        "tools": tools,
    }


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("whitebox_tools.json")
    pack = make_pack(sys.argv[1])
    out.write_text(json.dumps(pack, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(pack['tools'])} tools from {pack['generated_from']} -> {out}")


if __name__ == "__main__":
    main()
