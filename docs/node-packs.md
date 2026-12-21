# Writing node packs

A node pack is a folder of manifest files (`.yaml`, `.yml` or `.json`). Each manifest turns
one command-line tool into a node. No Python needed.

QNodes loads packs from:
- `nodepacks/` in the plugin folder (bundled with the plugin)
- `<QGIS profile>/qnodes/nodepacks/` (your own; these override bundled ones with the same `id`)

## Example

```yaml
id: cloudcompare.sor_filter          # unique; prefix with the pack name
label: Statistical Outlier Removal
category: Point Cloud / CloudCompare # shown in the add-node menu
description: Removes isolated points.
executable:                          # per OS; leave an OS out if the tool does not exist there
  windows: "{config.cloudcompare_path}"
  linux: "{config.cloudcompare_path}"
  macos: "{config.cloudcompare_path}"
inputs:
  cloud: { type: pointcloud, format: [las, laz] }
  knn:   { type: integer, default: 6, min: 1, label: Neighbours }
  sigma: { type: number, default: 1.0 }
outputs:
  cleaned: { type: pointcloud, format: las }
command: >-
  -SILENT -AUTO_SAVE OFF -O {cloud} -SOR {knn} {sigma}
  -C_EXPORT_FMT LAS -SAVE_CLOUDS FILE {cleaned}
settings:                            # optional: how the settings dialog shows cloudcompare_path
  cloudcompare_path: { label: CloudCompare program, type: file }
policy: manual                       # manual (default) or auto
progress_regex: "(\\d+)%"            # optional: first group = percent
success_codes: [0]                   # optional
retry_codes: [101]                   # optional: exit codes after which the tool runs once more
env: { OMP_NUM_THREADS: "4" }        # optional
version: 1                           # bump when behaviour changes (clears cached results)
```

## Fields

- `executable`: a string (same on every OS) or a mapping with `windows`, `linux`, `macos`.
  `{config.NAME}` is read from QGIS settings (`qnodes/tools/NAME`); users set it in the QNodes
  settings dialog (toolbar › ⚙ Settings). A bare program name is looked up on `PATH`.
- `settings` (optional): how the dialog shows each `{config.NAME}` the pack uses:
  `{NAME: {label, type: file|folder, description, find}}`. With `find: program_name` the user
  may choose a folder (e.g. the unzipped download): QNodes looks for `program_name` (or
  `program_name.exe`) up to three folders deep inside it. A `.zip` file gets "unzip it first".
  `install: {windows: URL, linux: URL, macos: URL, macos-arm64: URL}` (zip files; `https://`, or
  `file://` for a team share) adds a **Download and set up…** button to the setting: after the
  user's yes, QNodes downloads the zip for this computer through QGIS's network access (proxy
  settings apply), unpacks it into `<QGIS profile>/qnodes/tools/<setting>/` (replacing an earlier
  copy only once the new one is complete) and fills in the folder. `install_size: "about 25 MB"`
  is shown when asking. Zip entries that point outside the folder are refused. Without it, a placeholder followed by a
  path separator (`{config.snap_home}/bin/gpt`) is shown as a folder, anything else as a program.
- `inputs` / `outputs`: name → `{type, default, label, optional, format, min, max, choices}`.
  Types: `vector raster pointcloud mesh number integer bool string field crs extent file any`.
  More input options:
  - `description`: shown when hovering the input on the node.
  - `flag: "--fix_flats"` (bool inputs): ticked passes the flag, unticked passes nothing. Use
    `{name}` alone in the command. (Other bools are passed as `true` / `false`.)
  - `multi: true` with `separator: ";"`: any number of layers, passed as one argument
    (`a.tif;b.tif`).
  - `accepts: [number, integer]` on a layer input: a Number node can be linked instead of a
    layer (tools that take "a raster or a constant").
  - `widget: field` with `parent: <layer input>`: pick a field name of that layer.
  - `format: [tif, shp]` on an `any` input: a raster is passed as `.tif`, a vector as `.shp`.
- Outputs with `copy_of: <input>`: for tools that **change their input file** (add a field,
  edit cells). The tool gets a copy of the input, never the user's file, and the changed copy
  is the output. No `format` needed.
- Data outputs (`vector raster pointcloud mesh file`) need a `format`. QNodes chooses the
  output path; use `{name}` in the command where the tool expects it.
- A `string` output receives the tool's console output.
- `command`: argument template. It is split into arguments first and then filled in, so paths
  with spaces are safe. An argument that uses an unset optional input is dropped whole, so
  `--max_depth={max_depth}` disappears when Max depth is empty.

## Pack files: many tools in one file

A program with hundreds of tools fits in one JSON/YAML file. `defaults` holds what every tool
shares; each entry in `tools` is a normal manifest and wins over the defaults:

```json
{
  "format": "qnodes-pack",
  "defaults": {"executable": "{config.whitebox_tools}", "progress_regex": "(\\d+)%"},
  "tools": [
    {"id": "whitebox.fill_depressions", "label": "Fill Depressions", "command": "--run=FillDepressions --dem={dem} --output={output}",
     "inputs": {"dem": {"type": "raster", "format": ["tif"]}}, "outputs": {"output": {"type": "raster", "format": "tif"}}}
  ]
}
```

A broken tool in a pack file is reported on its own; the other tools still load.

## WhiteboxTools

`nodepacks/whitebox/whitebox_tools.json` holds all usable WhiteboxTools tools (473 of
v2.4.0), in categories *WhiteboxTools / Hydrological Analysis*, *… / LiDAR Tools*, and so on.
It is generated from the program itself:

```
python nodepacks/whitebox/make_pack.py <path to whitebox_tools[.exe]> [output.json]
```

Run it for another WhiteboxTools version and put the result in
`<QGIS profile>/qnodes/nodepacks/whitebox/` to override the bundled pack. What the generator does:

- Tools that change their input (Polygon Area, In Place Add, …) get a copy (`copy_of`).
- Tools that only print a result (Raster Summary Stats, …) have a text output `report`.
- LiDAR inputs are always required: without one, WhiteboxTools would process every file in
  its working folder.
- Tools that write next to their inputs, into folders or install things are left out.
- LiDAR tools are manual (they only run on Run or a ▶ click); the others also run live.

## Data in and out

- Layer inputs: if the layer is already a file in an accepted `format`, that file is passed
  directly. Otherwise it is converted to the first listed format in the temp folder.
- Outputs are loaded back as layers of the declared type.
- In preview runs the tool automatically receives the sampled (smaller) data.
- Each run gets new output file names, so a new run never overwrites the file of a cached result.

## Stop

When the user presses Stop, QNodes ends the tool **and every process it started** (Windows:
`taskkill /T`; Linux/macOS: the tool runs in its own process group, which gets SIGTERM, then
SIGKILL after 3 s). This is checked every 0.1 s, even while the tool prints nothing. The
outputs the tool was writing are deleted. Tools get no keyboard input (stdin is closed) and,
on Windows, no console window.

## Testing a manifest

`pytest tests/test_manifest.py::test_example_packs_load` checks that every bundled manifest
parses. For your own pack, add the folder to that test or load it with
`qnodes.core.manifest.discover_manifests(folder)`.
