# QNodes design

QNodes is a node-based, non-destructive processing editor for QGIS. Graphs evaluate live
on a sample of the data, and nothing is written to disk until an Export node runs on the
full data.

## Goals and decisions

| Topic | Decision |
|---|---|
| QGIS versions | 3.40+ (Qt5) and QGIS 4 (Qt6) from **one codebase** (3.28 until 0.1: too many gaps in its Python API) |
| Platforms | Windows, Linux, macOS. External tools declare executables per OS; nodes for tools missing on the current OS are shown greyed out |
| Main use | Vector workflows first, then raster / remote sensing, then point clouds |
| Running | **Live** (automatic, preview data only), **Run preview** and **Run full** |
| Partial data | A sampling percentage / region is used for every non-full run |
| Audience | Public. Not on the QGIS plugin repository yet, but kept ready for it (GPL-2.0-or-later, `metadata.txt`, no binaries) |
| License | GPL-2.0-or-later |

## Architecture

```
qnodes/            (repository root = plugin folder)
  qnodes.py        plugin class (menu, toolbar, dock)
  core/            pure Python, no QGIS imports, unit-tested with pytest
    sockets.py     socket types + implicit conversions
    registry.py    NodeType, NodeRegistry, NodeContext, RunPolicy
    graph.py       Node, Link, Graph (validation, cycle check, JSON)
    engine.py      evaluation: topological order, caching, run modes, error isolation
    sampling.py    sampling modes, deterministic random subset, runtime estimate
    manifest.py    external tools from YAML/JSON manifests
    builtin_nodes.py
  qgis_nodes/      node providers that need QGIS
    processing_nodes.py   every Processing algorithm -> node type
    processing_provider.py   library groups -> Processing algorithms (provider "qnodes")
    io_nodes.py           layer inputs (sampling happens here), viewer, export
    io_adapter.py         layers <-> files for external tools
  ui/              dock, editor canvas, background task
  nodepacks/       bundled example node packs
  compat.py        Qt5/Qt6 and QGIS 3/4 shims
```

The split between `core` and the QGIS layer matters: everything about *how a graph runs*
can be tested in CI on all three OSes in under a second, without QGIS installed.

### Graph evaluation

1. The engine walks the nodes needed for the requested targets in topological order.
2. Each node gets a **cache key**: hash of (node type + version, input values, upstream keys,
   sampling key). Unchanged nodes are served from the cache, so editing one parameter only
   re-runs that node and the nodes after it.
3. A failing node is marked `error`; nodes after it are `skipped`; other branches still run.
4. Unknown node types (a pack not installed) load as `unavailable` instead of breaking the file.
5. Graphs run in a `QgsTask` on a **snapshot** of the graph, so edits during a run are safe.

### Run modes

| Mode | Data | Manual nodes | Triggered by |
|---|---|---|---|
| `AUTO` (Live) | sample | stop there (`blocked`) unless already cached | every edit, debounced 400 ms |
| `PREVIEW` | sample | run | "Run preview" button |
| `FULL` | all data | run | "Run full" button |

Node types have a default `RunPolicy` (`auto` / `manual`). External tools and Export default
to `manual`; the user can override per node.

## Sampling ("Preview %")

Sampling happens where data enters the graph: in layer input nodes, and on the layer outputs of
nodes without any links in (random points, grids; `NodeRegistry.output_sampler`). Everything
downstream just receives smaller layers, including external tools.

| Mode | Vector | Raster | Point cloud | Use for |
|---|---|---|---|---|
| `region` (default) | features in a shared extent | clip window | extent filter | anything spatial: keeps neighbours, topology and overlays intact |
| `random` | deterministic `hash(seed, fid) < p` | (falls back to region) | decimation | attribute / statistics logic |
| `first_n` | first N features | (falls back to region) | (falls back to region) | quickest smoke test |
| `low_res` | (region) | coarser pixels, same extent | decimation | visual checks of raster chains |

Rules:
- Random sampling must be **deterministic** so repeated previews use the same subset and the
  cache stays valid.
- One region is shared by **all** inputs (transformed to each layer's CRS), so joins and
  overlays between layers still find each other. Independent random samples would not.
- An input can opt out ("Always use full data"), e.g. a small lookup layer.
- Preview results are labelled (`Buffer [PREVIEW 10%]`), and **Export refuses preview data**.
- After a preview the status bar shows a rough full-run estimate (linear extrapolation).

## Node providers

1. **Processing algorithms** (automatic): parameters are mapped by their type string;
   destination parameters become outputs (`TEMPORARY_OUTPUT`; point clouds a `.copc.laz` in the run's temp
   folder when the tool can write COPC, so they never need indexing). Algorithms with an unsupported
   *required* parameter are skipped, and algorithms that modify their input in place are
   excluded.
2. **Built-in nodes**: values, math, layer inputs, viewer, export.
3. **External tools** via manifests (see [node-packs.md](node-packs.md)).
4. **Python nodes** (phase 2): a small decorator-based SDK.

## External tools: rules

- Executables come only from manifests installed locally and from local settings
  (`{config.snap_home}`). A `.qgn` graph file only names node types; it can never carry a path
  to a program.
- Graphs from a project or a `.qgn` file are untrusted. Before a run reaches a node that acts
  outside QNodes (external tools, Export, Processing tools that change files in place, use
  databases, download, change the project, run Python, scripts or models; rules in
  `core/trust.py`), the user sees what each will do and confirms. The answer is stored per
  fingerprint of those nodes and their values in the user's QGIS settings, never in the project.
- Commands are built as argument lists and run **without a shell**. The template is split into
  arguments before values are substituted, so values with spaces stay one argument and cannot
  inject extra arguments.
- Tools run **out of process**. Loading vendor DLLs into QGIS is not supported: a crash would
  take down the user's QGIS. Wrap a DLL in a small worker script and call it as a tool.
- Data goes through files. The I/O adapter reuses a layer's file when the tool accepts its
  format, else converts (GPKG/SHP/GeoJSON/FGB, GeoTIFF, LAS/LAZ).
- Phase 4: node packs can declare their own Python environment (conda/venv) for tools such
  as `esa_snappy` that need different dependencies from QGIS.
- Phase 4: chains of SNAP nodes compile into **one gpt graph XML**, chains of PDAL nodes into
  **one PDAL pipeline**: one process, no intermediate files.

## File formats

- `.qgn`: JSON, `{"format": "qnodes-graph", "version": 1, "nodes": [...], "links": [...]}`,
  plus `"groups": {id: {name, inputs, outputs, nodes, links}}` when the graph uses node groups
  (group nodes have type `group:<id>`; older QNodes shows them as missing nodes).
  Also stored inside the QGIS project (`qnodes/graph` entry). Readers refuse newer versions.
- Node manifests: YAML or JSON, see [node-packs.md](node-packs.md).

Both are versioned from day one because other people will write graphs and packs.

## Qt5 / Qt6 rules

- Import Qt only via `qgis.PyQt`.
- Always use fully scoped enums: `Qt.AlignmentFlag.AlignLeft`, `QgsTask.Flag.CanCancel`.
- `exec()`, never `exec_()`. Mouse events: `event.position()` with fallback to `event.pos()`.
- QGIS enums that moved to `Qgis.*` in 3.36 go through `compat.py`.
- CI runs the QGIS tests in the official Docker images: 3.40 (oldest supported), 3.44 (LTR) and
  `latest` (QGIS 4 / Qt6).
- QGIS 4.4 has no Python `ParametersPanel` any more: the node parameter dialog uses the C++
  `QgsProcessingParametersWidget` there (`ui/params_dialog.py`). Its field mapping widgets
  crash if the project is cleared while they exist, so parameter dialogs are deleted at once.
- `QAction` comes from `QtGui` (Qt6), with a `QtWidgets` fallback (Qt5).
- A floating dock is a Qt tool window (no maximize, no Windows snap). The editor turns itself into a
  normal window owned by QGIS once the mouse is released (`CustomizeWindowHint`, or Windows greys out
  maximize). Qt does not lay out the main window again when a dock floated from code is docked back
  (it stays at its floating place, invisible), so `_relayout_main` re-applies the layout.
- Floating, the title bar is left to the system (Qt's dock drag would fight the native move), and
  empty bar space is a grip: `startSystemMove()`, or in full screen, jump to the screen under the mouse.
- Point cloud *sampling* uses the PDAL Processing algorithms, which need QGIS 3.32+.

## Roadmap

**Phase 1: MVP**
- [x] Graph model, JSON format, validation
- [x] Engine: caching, run modes, error isolation, cancel
- [x] Sampling: region / random / first N / low-res; runtime estimate
- [x] Processing algorithms as nodes; layer input, viewer, export nodes
- [x] Dock with run and sampling controls, background task, log
- [x] Node editor: node items, sockets coloured by type, link dragging, inline value widgets
- [x] Add-node search menu (Shift+A / Tab), link-drag search for fitting nodes
- [x] Node status badges (cached / running / blocked / error / preview), timings
- [x] "Draw preview region" map tool (`ui/region.py`): drawn or the map view, shown on the canvas, saved in the project
- [x] Field / band pickers from the upstream layer, expression builder with upstream fields
- [x] Every Processing parameter type: QGIS's own parameter panel per node, multi-input
      sockets, data-defined values (stored or linked), layers as extent/CRS, JSON codec for
      QGIS values, main-thread-only algorithms called safely from background runs
- [x] Node groups UI (Ctrl+G, edit inside, breadcrumbs)
- [x] Frames and comments (`ui/frames.py`, `Graph.frames`): editor only, saved with the graph and
      its groups, undo / copy / paste like nodes; a frame carries what is inside when dragged
- [x] Reroute points (`qnodes.reroute`, built in like Group Input/Output): links around them in
      `flatten`, so runs, caching and results are the same as without; typed by what arrives
- [x] Undo/redo, copy/paste, duplicate, mute, collapse, cut links, layer drag & drop
- [x] Thread-safe runs: each run gets its own copies of project layers; results are
      handed between threads explicitly; runs never overlap (see `qgis_nodes/runtime.py`)

**Phase 1b: everyday use** (added while the team started using it)
- [x] Runs only what feeds a Viewer or Export; unchanged nodes are never re-run
- [x] Several graphs per project (tabs), import/export `.qgn`, redesigned dock
- [x] Progress for the whole run and each node; Stop is safe at any moment
- [x] Preview samples the chosen share of the features; data made by nodes without inputs
      (random points, grids) is sampled too
- [x] Built-in help in English and German (F1), settings dialog, plugin icon
- [x] Styling, step 1: Style and Labels nodes with QGIS's own dialogs, preview styling kept,
      styles saved on export
- [x] Styling, step 2: quick nodes: Single colour, Categorized, Graduated, Raster colours,
      Simple labels
- [x] Export: Format field and file types; QGIS's own *Save Vector/Raster Layer as…* dialogs
      stored in the node; safe staged writing
- [x] Drop a node onto a link to insert it; add-node search grouped by topic
- [x] Nodes make room (`core/layout.py`): an insert pushes the nodes after it right; nodes under
      a dropped / added node slide away; pastes land in free space. One undo step, can be switched off
- [x] Editor full screen (F11) and a real window when floating (maximize, snap, second screens)
- [x] QGIS 4.4 (Qt 6.11) on Windows: every QGIS test passes, and the desktop app loads the
      plugin, runs a graph and unloads it
- [ ] Checked by hand on Linux and macOS (CI runs the tests on Linux with QGIS 3.40, 3.44 and
      the latest image)

**Phase 2: vector power**
- [x] Field nodes compiled to `QgsExpression` (`core/fields.py`): Attribute, Geometry Value, Field Math,
      Compare, Logic, Switch, Expression; a chain is one expression (shown on the node, built without a
      run), evaluated by the expression / data-defined parameter it ends in
- [x] Node groups: collapse a subgraph, exposed inputs/outputs, nesting, shared by copies;
      runs flatten them (`core/nodegroups.py`), so caching and sampling are unchanged
- [x] Group library: save a group (`.qngroup`), offered in every project; own and team folder
      (`core/grouplib.py`); renaming group sockets; removing unused groups
- [x] Groups of the library as Processing algorithms (Processing Toolbox › QNodes; batch mode,
      Model Builder, Python), `qgis_nodes/processing_provider.py`; a whole graph in one click
      (`core/graphtool.py`: layer inputs -> parameters, viewers/exports -> outputs, chosen values)
- [x] Python node SDK (`sdk.py`, `core/pynodes.py`, `qgis_nodes/python_nodes.py`): `@node` functions in
      `.py` files (own folder and the team library's `nodes` folder) are node types; reloaded on save
      (the file hash is part of the cache key); `ctx.run` for Processing; optional main thread; trust prompt

**Phase 3: external tools**
- [x] Manifest format, per-OS executables, safe command building, output streaming
- [x] Settings dialog for tool paths
- [x] Trust prompt for graphs from projects and files (external tools, in-place edits, databases, downloads, Python)
- [x] Pack files with many tools (`format: qnodes-pack`), switches, multi-file inputs, layer-or-number inputs,
      `copy_of` outputs for tools that change their input
- [x] WhiteboxTools pack: 473 tools generated from the program (`nodepacks/whitebox/make_pack.py`)
- [x] Download and set up (`core/toolinstall.py`): a setting's `install` URLs give a button that downloads,
      unpacks into the profile and sets the tool (first step towards the pack manager)
- [x] PDAL pipeline nodes (`core/pdalpipe.py`, `qgis_nodes/pdal_nodes.py`): stage nodes (outliers, SMRF ground,
      classes, range, expression, thin, height above ground, reproject, crop, assign, any filter) pass a
      `pipeline` value (source file + stage dicts, no layers); → Point cloud (COPC) / → Raster (writers.gdal)
      run it once with `pdal pipeline`. The chain is shown on each node (⛓). PDAL from QGIS, or Settings
- [x] Point clouds and threads: point cloud layers for results and viewers are made on the main thread
      (`runtime.pointcloud_on_main`) and never start QGIS's indexing (`skipIndexGeneration`; COPC opens with
      the "copc" provider, `.vpc` with "vpc"). The Viewer turns a file without an index into COPC in the run
      (`io_nodes.display_source`): removing a layer QGIS still indexes, or two indexings of one file, crash
      QGIS. A graph started while QGIS still indexes a user's LAS/LAZ waits and re-runs by itself
- [ ] Node packs: GDAL extras, CloudCompare (beyond the example)

**Phase 4: remote sensing and isolation**
- [ ] SNAP pack + gpt graph compilation (one example manifest so far: `nodepacks/snap`)
- [ ] Per-pack Python environments
- [ ] Node pack manager (install from zip / git URL)
