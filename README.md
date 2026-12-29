# <img src="icon.svg" width="40" align="top" alt=""> QNodes

**Node-based, non-destructive processing for QGIS.**

Build workflows by connecting nodes. Results update live on a small sample of your data, so
you can try things on big datasets in seconds, then run the full data once you're happy.
Nothing is written to disk until you export.

- Every QGIS Processing algorithm is available as a node (native, GDAL, GRASS, PDAL, SAGA, ...)
- **Live / Run preview / Run full**, with a preview sample: a shared region (automatic, or drawn
  on the map / taken from the map view), a random %, the first N features, or lower resolution
- Runs are made for the outputs: only nodes connected to a Viewer or Export node run.
  After an edit only the edited node and what follows it re-run; everything else, including
  viewers already on the map, comes from the cache. A new graph starts with a Viewer and an
  Export node; Export writes files only with Run full
- External command-line tools (SNAP, CloudCompare, PDAL, WhiteboxTools, ...) become nodes
  with a small YAML file. See [docs/node-packs.md](docs/node-packs.md). Where the programs
  are installed is set once in the settings dialog (toolbar › ⚙ Settings)
- QGIS 3.40+ and QGIS 4 · Windows, Linux, macOS

![QNodes editor](docs/images/editor.png)

> **Status:** available in the official QGIS plugin repository. What changed in each version is in
> [Releases](https://github.com/a-saadallah/QNodes/releases), and what comes next is in the roadmap in
> [docs/DESIGN.md](docs/DESIGN.md). Found a problem? Please report it on the
> [issue tracker](https://github.com/a-saadallah/QNodes/issues).

## Install

**From QGIS (recommended):** *Plugins › Manage and Install Plugins › All*, search for
**QNodes** and click *Install Plugin*. Then open *Plugins › QNodes › QNodes Editor*.

**From a zip:**

1. Get `qnodes-<version>.zip` from the
   [Releases](https://github.com/a-saadallah/QNodes/releases) page,
   or build it with `python scripts/deploy.py --zip` (written to `dist/`).
2. In QGIS: *Plugins › Manage and Install Plugins › Install from ZIP*.
3. Open *Plugins › QNodes › QNodes Editor*.

**From a clone (for development):** the repository itself is the plugin folder (it started
from a QGIS Plugin Builder template). Clone it into a folder named **`qnodes`**, then set the environment variable
`QGIS_PLUGINPATH` to the folder that *contains* the clone, e.g. `D:\QGSNodes` for a
clone at `D:\QGSNodes\qnodes`, and restart QGIS. Code changes then only need a plugin
reload. QGIS treats every folder in that path as a plugin, so keep other folders out of it.
Alternatively, `python scripts/deploy.py` links the clone into your QGIS profile.

## Using the editor

New to QNodes? The [tutorial](https://a-saadallah.github.io/QNodes/tutorial/) builds five graphs step by step, with
screenshots, using only tools that come with QGIS.

The built-in help explains every symbol, colour and shortcut: press **F1** in the editor,
click **?** in the toolbar, or use *Plugins › QNodes › QNodes Help*. It opens
[help/index.html](help/index.html) in your browser, or the German
[help/index.de.html](help/index.de.html) when QGIS runs in German.

| Action | How |
|---|---|
| Node groups | Select nodes and press **Ctrl+G**: one group node with the links as inputs and outputs. Double-click (or Tab) to edit inside, **U** to back out; link to the dashed socket of Group Input/Output to add a socket; copies share the group; **Ctrl+Alt+G** ungroups. Right-click › *Save to library…* offers a group in every project (your own library, or a team folder set in Settings) |
| Groups as Processing tools | Every library group is also a tool in *Processing Toolbox › QNodes*: inputs become parameters, outputs become outputs. Use it in batch mode, Model Builder or Python (`processing.run("qnodes:<group_name>", {...})`) |
| Graph as Processing tool | The <img src="ui/export_tool.svg" width="16" alt=""> button in the toolbar (or graph menu › *Export as Processing tool…*): layers become inputs, viewers and exports become outputs, ticked values become parameters. The graph itself is not changed |
| Several graphs | Tabs above the editor: **+** adds one, double-click renames, drag to reorder, right-click or *Graphs* to duplicate, delete, import or export (`.qgn`). All graphs are saved in the QGIS project |
| Run | **Run preview** (**Ctrl+Enter**) · **Run full** (**Ctrl+Shift+Enter**) · **Live** re-runs after every change · **Stop** (**Esc**): safe at any moment, finished nodes are kept, exports never leave half-written files, external tools end with their child processes. Graphs from projects or files ask once before running external tools, writing files, using databases or the internet |
| Add a node | **Shift+A**, **Tab**, double-click the canvas, or **Add node**: type to search or browse the groups (Vector, Raster, Style, …) |
| Add a layer | Drag it from the QGIS *Layers* panel onto the canvas |
| Connect | Drag from a socket to another socket. Drag out of a connected input to detach |
| Add a fitting node | Drop a link on empty canvas: the search only shows nodes that fit. Or drag an unconnected node onto a link to insert it (Alt: just move); the nodes after it slide right to make room |
| No overlapping nodes | Drop or add a node on top of others and they slide out of the way; pasted nodes land in free space (Settings › *Make room for nodes*) |
| Cut links | **Ctrl + right-drag** across them |
| Per-feature values (field nodes) | **Attribute**, **Geometry Value**, **Field Math**, **Compare**, **Logic**, **Switch**, **Expression**: a chain becomes one QGIS expression (shown on the node) for *Extract by expression*, *Field calculator* or any data-defined value such as a per-feature Buffer distance |
| WhiteboxTools | 473 terrain, hydrology, LiDAR, image and GIS tools as nodes (*Add node › WhiteboxTools*). In ⚙ Settings, *Download and set up…* gets WhiteboxTools (free, about 25 MB) for this computer and sets it; or unzip a download yourself and choose that folder. Tools that change their input work on a copy |
| Point clouds with PDAL | *Add node › Point Cloud / PDAL pipeline*: **Remove outliers**, **Classify ground (SMRF)**, **Keep classes**, **Filter by range / expression**, **Thin points**, **Height above ground**, **Reproject**, **Crop**, **Assign values**, any PDAL filter. Steps chain into one PDAL pipeline (shown on each node) that **Pipeline → Point cloud** or **Pipeline → Raster** (DTM, DSM, density) runs in one go, with the PDAL that comes with QGIS |
| Your own nodes in Python | Arrow next to ⚙ Settings › *New Python node file…*: a file with two examples in `<QGIS profile>/qnodes/nodes/`. Each function with `@node(...)` (from `qnodes.sdk`) is a node with sockets, value fields, previews and caching; `ctx.run("native:buffer", ...)` runs Processing inside it. Saving the file reloads it at once. Team nodes: the `nodes` folder of the team library. See `sdk.py` |
| Reroute points | Double-click a link (or **Shift + right-drag** across links) for a dot that routes it; drag it, link on from it; **X** removes it and keeps the link. Never runs |
| Frames and comments | **Ctrl+J** puts a coloured, titled frame around the selected nodes: drag its title to move it with everything inside, its corner to resize; right-click for colour and *Fit to the nodes inside*. **Shift+C** adds a comment (a note). Both are saved with the graph and never run |
| Full screen, second screen | <img src="ui/full_screen.svg" width="16" alt=""> button or **F11**: the editor fills the screen it is on (**F11**/**Esc** puts it back); drag the empty space of its bars to move it to another screen. Floated, the editor is a normal window: drag its title bar or empty bar space (also out of maximized, to another screen, or to snap), double-click to maximize; *Dock back* in the toolbar returns it to QGIS |
| Change a number | Drag the field left/right (**Shift**: fine), or click and type (`2*5`, `sqrt(2)` work) |
| See a result on the map | **Ctrl+Shift+click** a node (repeat to cycle its outputs) |
| Style and label results | **Style** and **Labels** nodes before the Viewer/Export: click *Edit style…* / *Edit labels…* for QGIS's own dialogs, or use a `.qml`/`.sld` file. Export saves the style (inside a GeoPackage, else a `.qml` beside the file). Quick nodes with plain fields: **Single colour**, **Categorized**, **Graduated**, **Raster colours**, **Simple labels**. Your own styling of preview layers is kept between runs |
| Export | Click *Export settings…* on the Export node for QGIS's own *Save Vector/Raster Layer as…* dialog, matching the incoming data (all formats, CRS, fields, extent, options, raster resolution and pyramids); stored in the node and used on every Run full. Or just set **Path** (the file ending picks the format; **Format** is under Advanced) |
| Run a manual node | Click its ▶ badge |
| Duplicate · copy/paste | **Shift+D** · **Ctrl+C / Ctrl+V** |
| Mute · collapse · delete | **M** · **H** (or the header arrow) · **X / Del** |
| All parameters of a node | Double-click the node body, or right-click › *Parameters…*: QGIS's own Processing panel (field mapping, aggregates, ƒ data-defined buttons, …) |
| Pick a field or band | Click the field: lists the fields/bands of the layer connected upstream (several can be ticked where allowed) |
| Write an expression | Click an expression field: QGIS expression builder with the upstream fields and sample values |
| Data-defined value | **Alt+click** a value marked data-defined, or connect a String node (its text is the expression) |
| Extent · point · CRS | Click: map canvas extent, draw/click on the map, a layer's extent, or the CRS picker. Or connect a layer to an extent/CRS input |
| Several layers into one input | Pill-shaped sockets take any number of links (Merge, Raster calculator, …) |
| Rename a node | Double-click its header |
| Frame all · selected | **Home** · **F** |
| Undo · redo | **Ctrl+Z** · **Ctrl+Shift+Z** |
| Pan · zoom | Middle-drag or **Alt**+drag · mouse wheel |

Every Processing algorithm QGIS offers is a node (~400 in a standard install, more with
plugins), with every parameter type. Left out on purpose: algorithms that edit a layer or
the project in place (QNodes never changes your data) and selection tools. Algorithms QGIS
marks as main-thread-only (layouts, some exports, Execute SQL) start as manual nodes.

Badges: green = up to date, dark green = from cache, ▶ = manual node waiting, red = error
(hover for the message). The orange tag shows results computed on a preview sample.
The status bar shows what the last run did; **Log** opens the run log (it counts new errors).
Viewer layers go to the *QNodes Preview* group, one sub-group per graph.

## Development with VS Code

```bash
git clone https://github.com/a-saadallah/QNodes.git
```

```bash
cd QNodes
```

```bash
pip install -r requirements-dev.txt
```

```bash
python -m pytest
```

The core tests need no QGIS. To try the plugin in QGIS, set `QGIS_PLUGINPATH` to the
folder containing the clone (see Install), or link the plugin into your QGIS profile (on Windows a
junction is used, so no admin rights are needed):

```bash
python scripts/deploy.py
```

Then restart QGIS, enable **QNodes** in *Plugins › Manage and Install Plugins*, and open
*Plugins › QNodes › QNodes Editor*. Install the **Plugin Reloader** plugin to reload after
code changes without restarting QGIS.

VS Code tasks (*Terminal › Run Task*): link plugin, build plugin zip, run core tests.

**Debugging inside QGIS:** install the *debugvs* plugin in QGIS (or call
`import debugpy; debugpy.listen(5678)` from the QGIS Python console), then run the
"Attach to QGIS" launch configuration.

**Code completion for QGIS:** `.vscode/settings.json` lists the usual QGIS Python paths for
Windows, Linux and macOS. Adjust the Windows path to your QGIS version.

## Project layout

```
__init__.py        classFactory() for QGIS
qnodes.py          plugin class: menu, toolbar button, dock
metadata.txt       plugin metadata
compat.py          Qt5/Qt6 and QGIS 3/4 shims
core/              engine, graph, sampling, manifests, Python node loader (pure Python, no QGIS)
sdk.py             the Python node SDK (@node, Input, Output)
qgis_nodes/        Processing nodes, layer inputs, viewer, export
ui/                dock, editor, background task
nodepacks/         bundled external tool manifests
help/              the help page: index.html (English), index.de.html (German)
tests/             core tests (pytest, no QGIS needed)
tests_qgis/        smoke and editor tests run inside QGIS Docker images in CI
docs/              design and node pack docs
scripts/           deploy.py (link into QGIS profile / build zip)
```

The zip built by `scripts/deploy.py --zip` contains only the plugin files, not tests,
docs or tooling.

## Support the project

QNodes is free and stays free. If it is useful to you or your organisation, you can leave a tip through
**♥ Support QNodes** on the editor's toolbar (also in *Plugins › QNodes*). The links live in
[core/support.py](core/support.py); `scripts/deploy.py --zip` warns while they are still placeholders.

## License

GPL-2.0-or-later. See [LICENSE](LICENSE).
