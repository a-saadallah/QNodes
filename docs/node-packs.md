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
env: { OMP_NUM_THREADS: "4" }        # optional
version: 1                           # bump when behaviour changes (clears cached results)
```

## Fields

- `executable`: a string (same on every OS) or a mapping with `windows`, `linux`, `macos`.
  `{config.NAME}` is read from QGIS settings (`qnodes/tools/NAME`); users set it in the QNodes
  settings dialog (toolbar › ⚙ Settings). A bare program name is looked up on `PATH`.
- `settings` (optional): how the dialog shows each `{config.NAME}` the pack uses:
  `{NAME: {label, type: file|folder, description}}`. Without it, a placeholder followed by a
  path separator (`{config.snap_home}/bin/gpt`) is shown as a folder, anything else as a program.
- `inputs` / `outputs`: name → `{type, default, label, optional, format, min, max, choices}`.
  Types: `vector raster pointcloud mesh number integer bool string field crs extent file any`.
- Data outputs (`vector raster pointcloud mesh file`) need a `format`. QNodes chooses the
  output path; use `{name}` in the command where the tool expects it.
- A `string` output receives the tool's console output.
- `command`: argument template. It is split into arguments first and then filled in, so paths
  with spaces are safe. Arguments that come out empty (unset optional inputs) are dropped.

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
