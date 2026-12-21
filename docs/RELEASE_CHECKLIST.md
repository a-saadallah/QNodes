# Release checklist

Work through this before publishing a version. The automated part catches crashes and wrong
results on test data. The manual part checks what tests can't: your own data, and whether
results look right.

## 1. Automated

- [ ] `ruff check .` and `pytest -q tests`
- [ ] All QGIS suites on the newest QGIS and the current LTR (Windows):
      smoke, editor, params, style, quick_style, tool, region, fields, python_nodes, install,
      pdal, whitebox (`QNODES_WHITEBOX` set)
- [ ] CI is green on `dev`: QGIS 3.40, 3.44 and latest (Linux), core tests on Windows, macOS and Linux
- [ ] `python scripts/deploy.py --zip` prints no placeholder warning; the zip has no tests,
      binaries or `__pycache__`
- [ ] The zip installs into a **fresh QGIS profile** (*Plugins › Install from ZIP*) on the
      newest QGIS and the LTR, and the QGIS log shows no QNodes warnings

## 2. Manual, with your own data

Use a fresh profile or your normal one. Keep *View › Panels › Log Messages* open and watch the
**QNodes** and **Python** tabs.

**Vector**
- [ ] Drag a real layer (GeoPackage or shapefile, thousands of features) onto the canvas
- [ ] Buffer → Dissolve → Viewer: Run preview, then Run full; check the counts in the attribute table
- [ ] A field chain (Attribute → Field Math → Compare) in *Extract by expression*; the formula on the node matches
- [ ] Export to GeoPackage with *Export settings…* (CRS change, a few fields): the file opens and is correct

**Raster**
- [ ] A DEM: Hillshade or Slope → Viewer, preview at "lower resolution", then full
- [ ] Raster calculator with two inputs
- [ ] Export to GeoTIFF with creation options (e.g. COMPRESS=DEFLATE)

**Point cloud (PDAL)**
- [ ] Add a real LAS/LAZ, run a graph **while QGIS is still indexing it** (status bar): QNodes waits and runs by itself
- [ ] Remove outliers → Classify ground → Pipeline → Raster (DTM) and → Point cloud: both load and look right

**WhiteboxTools**
- [ ] Settings › *Download and set up…* on a machine without WhiteboxTools
- [ ] Fill Depressions → D8 Flow Accumulation on a real DEM

**Editor and project**
- [ ] Several graph tabs; save the project, close QGIS, reopen: graphs, values, frames, comments come back
- [ ] *Project › New*: the editor shows a fresh graph (nothing left from the old project)
- [ ] Open a project from someone else: the trust prompt appears before external tools or exports run
- [ ] Node groups: Ctrl+G, save to library, use it in another project and in the Processing Toolbox
- [ ] Graph › Export as Processing tool: run it from the toolbox and in batch mode
- [ ] Python nodes: New Python node file…, edit, save → the node updates
- [ ] Stop (Esc) during a long run: no half-written files, QGIS stays responsive
- [ ] Floating window, full screen (F11), second screen, dock back
- [ ] Help (F1) opens in English, and in German with QGIS in German

**Window sizes**
- [ ] Default (not maximised) QGIS window and a small laptop screen: are Run, Help and Support reachable?

## 3. Other systems

- [ ] Linux (CI covers the tests; one manual run in a real desktop is still worth it)
- [ ] macOS: at least install, open the editor and run one graph

## 4. Publishing

- [ ] `metadata.txt`: version, changelog, email (required by plugins.qgis.org), `experimental`,
      minimum QGIS version matches what CI tests
- [ ] Screenshots in the README and help match the current editor
- [ ] The repository is public, and the tracker and repository links open
- [ ] Tag the release (`git tag v0.1.2`) and upload the zip to <https://plugins.qgis.org/plugins/add/>
