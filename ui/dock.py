"""The QNodes dock: run controls, sampling controls, editor and log."""

from __future__ import annotations

import json

from qgis.core import QgsApplication, QgsMapLayer, QgsProject, QgsSettings
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..core.engine import Engine, RunMode, Status
from ..core.graph import Graph, changed_nodes
from ..core.sampling import SamplingMode, SamplingSettings, estimate_full_runtime
from ..qgis_nodes import runtime
from ..qgis_nodes.io_nodes import EXPORT_TYPE_ID, VIEWER_TYPE_ID
from .scene import GraphScene
from .task import GraphTask
from .view import SHORTCUTS, GraphView

PREVIEW_GROUP = "QNodes Preview"
PROJECT_SCOPE = "qnodes"
SETTINGS_TOOLS = "qnodes/tools"

SAMPLING_LABELS = [
    (SamplingMode.REGION, "Preview region"),
    (SamplingMode.RANDOM, "Random %"),
    (SamplingMode.FIRST_N, "First N features"),
    (SamplingMode.LOW_RES, "Low resolution"),
    (SamplingMode.NONE, "Full data"),
]


def tool_config() -> dict[str, str]:
    """External tool paths from QGIS settings (never from graph files)."""
    s = QgsSettings()
    s.beginGroup(SETTINGS_TOOLS)
    try:
        return {k: s.value(k, "") for k in s.childKeys()}
    finally:
        s.endGroup()


class QNodesDock(QDockWidget):
    def __init__(self, iface, registry, parent=None) -> None:
        super().__init__("QNodes", parent)
        self.setObjectName("QNodesDock")
        self.iface = iface
        self.registry = registry
        self.engine = Engine(registry, config=tool_config())
        self.task: GraphTask | None = None
        self._queued: tuple[RunMode, list[str] | None] | None = None  # run waiting for the current one
        self.viewer_layers: dict[str, str] = {}  # viewer node id -> preview layer id
        self.viewer_keys: dict[str, str] = {}  # viewer node id -> cache key of the layer shown
        self._last_run: Graph | None = None  # graph snapshot of the last finished run
        self.last_preview_seconds: float | None = None

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(400)
        self._debounce.timeout.connect(lambda: self.run(RunMode.AUTO))

        self._build_ui()

    # ---- UI ----------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(4, 4, 4, 4)

        bar = QHBoxLayout()
        self.auto_check = QCheckBox("Live")
        self.auto_check.setToolTip("Re-run automatically on changes (always on preview data)")
        self.preview_btn = QPushButton("Run preview")
        self.full_btn = QPushButton("Run full")
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.mode_combo = QComboBox()
        for mode, label in SAMPLING_LABELS:
            self.mode_combo.addItem(label, mode.value)
        self.fraction_spin = QDoubleSpinBox()
        self.fraction_spin.setRange(0.1, 100.0)
        self.fraction_spin.setValue(10.0)
        self.fraction_spin.setSuffix(" %")
        self.fraction_spin.setDecimals(1)
        self.add_btn = QPushButton("+ Add node")
        self.add_btn.setToolTip("Add a node (Shift+A in the editor)")
        self.help_btn = QPushButton("?")
        self.help_btn.setFixedWidth(26)
        self.help_btn.setToolTip("<pre>" + SHORTCUTS + "</pre>")
        self.new_btn = QPushButton("New")
        self.new_btn.setToolTip("Start a new graph (with a Viewer and an Export node)")
        self.open_btn = QPushButton("Open…")
        self.save_btn = QPushButton("Save…")
        for w in (
            self.add_btn,
            self.auto_check,
            self.preview_btn,
            self.full_btn,
            self.cancel_btn,
            QLabel("Sample:"),
            self.mode_combo,
            self.fraction_spin,
        ):
            bar.addWidget(w)
        bar.addStretch(1)
        bar.addWidget(self.new_btn)
        bar.addWidget(self.open_btn)
        bar.addWidget(self.save_btn)
        bar.addWidget(self.help_btn)
        layout.addLayout(bar)

        split = QSplitter(Qt.Orientation.Vertical)
        self.scene = GraphScene(self.registry, parent=self)
        self.scene.qgis_iface = self.iface
        self.view = GraphView(self.scene)
        self.scene.graphEdited.connect(self._edited)
        self.scene.runNodeRequested.connect(lambda nid: self.run(RunMode.PREVIEW, [nid]))
        self.scene.message.connect(self._message)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        split.addWidget(self.view)
        split.addWidget(self.log_view)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        layout.addWidget(split, 1)

        self.status = QLabel("Ready")
        layout.addWidget(self.status)
        self.setWidget(root)

        self.preview_btn.clicked.connect(lambda: self.run(RunMode.PREVIEW))
        self.full_btn.clicked.connect(lambda: self.run(RunMode.FULL))
        self.cancel_btn.clicked.connect(self.cancel)
        self.mode_combo.currentIndexChanged.connect(self._sampling_changed)
        self.fraction_spin.valueChanged.connect(self._sampling_changed)
        self.new_btn.clicked.connect(self.new_graph)
        self.open_btn.clicked.connect(self.open_file)
        self.save_btn.clicked.connect(self.save_file)
        self.add_btn.clicked.connect(
            lambda: self.view.open_search(
                self.view.mapToGlobal(self.view.viewport().rect().center()),
                self.view.mapToScene(self.view.viewport().rect().center()),
            )
        )
        self.help_btn.clicked.connect(lambda: self._message(SHORTCUTS.replace("\n", "   ·   ")))

    @property
    def graph(self) -> Graph:
        return self.scene.graph

    def _edited(self, affects_results: bool) -> None:
        if affects_results:
            self._drop_stale_viewers()
            self.graph_changed()

    def _message(self, text: str) -> None:
        self.status.setText(text)

    def sampling(self) -> SamplingSettings:
        mode = SamplingMode(self.mode_combo.currentData())
        if mode == SamplingMode.NONE:
            return SamplingSettings.full()
        # TODO(phase 1): "draw region" map tool sets region + region_crs.
        return SamplingSettings(mode=mode, fraction=self.fraction_spin.value() / 100.0)

    def _sampling_changed(self, *_):
        self.fraction_spin.setEnabled(
            SamplingMode(self.mode_combo.currentData()) not in (SamplingMode.NONE, SamplingMode.FIRST_N)
        )
        self.graph_changed()

    # ---- running -------------------------------------------------------------

    def graph_changed(self) -> None:
        """Call after every edit; triggers a debounced live run when enabled."""
        if self.auto_check.isChecked():
            self._debounce.start()

    def run(self, mode: RunMode, targets: list[str] | None = None) -> None:
        """Run `targets` (default: every connected Viewer/Export node) and what feeds them.

        Nodes that do not lead to an output never run, and nodes whose inputs
        did not change come from the cache."""
        if self.task is not None:
            # Never two runs at once: they share the result cache. The new run
            # waits; the current one is stopped only when its work is now useless.
            if not (self._queued and self._queued[0] != RunMode.AUTO and mode == RunMode.AUTO):
                self._queued = (mode, targets)
            if self._should_cancel(mode):
                self.task.cancel()
            return
        scope_all = targets is None
        if scope_all:
            targets = self.graph.output_nodes()
        if not targets:
            self.scene.apply_results({}, clear_others=True)
            if self.graph.nodes:
                self.status.setText("Nothing to run: connect a node to a Viewer or Export node")
            return
        self.engine.config = tool_config()
        sampling = self.sampling()
        order = self.graph.topological_order(targets)
        resources = runtime.prepare_resources(self.graph, order)  # main thread: copies of project layers
        self.task = GraphTask(
            self.engine,
            self.graph.to_dict(),
            mode,
            sampling,
            targets,
            resources,
            unchanged=self._shown_viewers(),
        )
        self.task.scope_all = scope_all
        self.scene.mark_running(self._likely_to_run(order))
        self.task.log.connect(self.log_view.appendPlainText)
        task = self.task
        task.taskCompleted.connect(lambda: self._finished(task))
        task.taskTerminated.connect(lambda: self._finished(task))
        self.cancel_btn.setEnabled(True)
        self.status.setText(f"Running {mode.value} ({sampling.label() or 'full data'})…")
        QgsApplication.taskManager().addTask(task)

    def _should_cancel(self, mode: RunMode) -> bool:
        """Stop the running task for a new run? Only when what it computes is outdated."""
        task = self.task
        if mode != RunMode.AUTO:
            return True  # an explicit run replaces whatever is running
        if task.mode != RunMode.AUTO:
            return False  # live edits never interrupt an explicit run; they run after it
        if task.sampling.cache_key() != self.sampling().cache_key():
            return True
        needed = set(task.graph.topological_order(task.targets))
        return bool(needed & changed_nodes(task.graph, self.graph))

    def _likely_to_run(self, order: list[str]) -> list[str]:
        """Nodes to show as running: those edited since the last run or without a result.
        The others will come from the cache, so they keep their status."""
        if self._last_run is None:
            return order
        dirty = changed_nodes(self._last_run, self.graph)
        items = self.scene.node_items
        return [
            nid
            for nid in order
            if nid in dirty
            or nid not in self._last_run.nodes
            or (nid in items and items[nid].status not in ("ok", "cached"))
        ]

    def _shown_viewers(self) -> dict[str, str]:
        """Viewers whose layer is still on the map: not re-run while their input is unchanged."""
        project = QgsProject.instance()
        return {
            nid: key
            for nid, key in self.viewer_keys.items()
            if project.mapLayer(self.viewer_layers.get(nid, "")) is not None
        }

    def _drop_stale_viewers(self) -> None:
        """Remove the preview layers of viewers that were deleted or disconnected."""
        live = set(self.graph.output_nodes())
        project = QgsProject.instance()
        for nid in [n for n in self.viewer_layers if n not in live]:
            layer_id = self.viewer_layers.pop(nid)
            self.viewer_keys.pop(nid, None)
            if project.mapLayer(layer_id):
                project.removeMapLayer(layer_id)

    def cancel(self) -> None:
        self._queued = None
        if self.task is not None:
            self.task.cancel()
        self.cancel_btn.setEnabled(False)

    def shutdown(self) -> None:
        """Plugin unload / QGIS exit: stop runs and free cached layers safely."""
        self.cancel()
        if self.task is not None:
            self.task.waitForFinished(5000)
            self.task = None
        runtime.dispose(self.engine)
        self.scene.schemas.clear()  # preview layers must go before QGIS shuts down

    def _finished(self, task: GraphTask) -> None:
        runtime.reclaim(task.resources.get(runtime.LAYER_KEY, {}).values())
        task.resources.clear()
        # Before another run can start: note the fields/bands of every result for the pickers.
        self.scene.capture_outputs(task.results)
        if not task.isCanceled():
            self._last_run = task.graph
        if task is self.task:
            self.task = None
            self.cancel_btn.setEnabled(False)
        if self._queued is not None:
            mode, targets = self._queued
            self._queued = None
            self.run(mode, targets)
            return
        errors = {nid: r.error for nid, r in task.results.items() if r.status == Status.ERROR}
        for nid, err in errors.items():
            self.log_view.appendPlainText(f"[{nid}] {err}")
        self._publish_viewers(task)
        msg = f"{task.mode.value} finished in {task.seconds:.1f}s"
        if not task.sampling.is_full:
            self.last_preview_seconds = task.seconds
            est = estimate_full_runtime(task.seconds, task.sampling)
            if est is not None:
                msg += f" · full run ≈ {est:.0f}s (estimate)"
        if errors:
            msg += f" · {len(errors)} error(s)"
        blocked = sum(1 for r in task.results.values() if r.status == Status.BLOCKED)
        if blocked:
            msg += f" · {blocked} node(s) waiting for Run preview / Run full"
        ran = sum(1 for r in task.results.values() if r.status == Status.OK)
        reused = sum(1 for r in task.results.values() if r.status == Status.CACHED)
        msg += f" · {ran} ran, {reused} unchanged"
        self.status.setText(msg)
        self.scene.apply_results(task.results, clear_others=task.scope_all)

    def _publish_viewers(self, task: GraphTask) -> None:
        project = QgsProject.instance()
        root = project.layerTreeRoot()
        group = root.findGroup(PREVIEW_GROUP) or root.insertGroup(0, PREVIEW_GROUP)
        for nid, node in task.graph.nodes.items():
            if node.type_id != VIEWER_TYPE_ID:
                continue
            result = task.results.get(nid)
            if result is None or not result.has_outputs:
                continue
            layer = result.outputs.get("layer")
            if not isinstance(layer, QgsMapLayer):
                continue
            self.viewer_keys[nid] = result.cache_key
            old = self.viewer_layers.pop(nid, None)
            if old and project.mapLayer(old):
                project.removeMapLayer(old)
            label = result.sampling_label
            layer.setName(
                f"{node.label or 'Viewer'}{f' [{label}]' if label and label not in layer.name() else ''}"
            )
            project.addMapLayer(layer, False)
            group.addLayer(layer)
            self.viewer_layers[nid] = layer.id()

    # ---- persistence -----------------------------------------------------------

    def default_graph(self) -> Graph:
        """A new graph starts with the two outputs: a Viewer and an Export node."""
        graph = Graph(self.registry)
        if VIEWER_TYPE_ID in self.registry:
            graph.add_node(VIEWER_TYPE_ID, position=(400.0, 0.0))
        if EXPORT_TYPE_ID in self.registry:
            graph.add_node(EXPORT_TYPE_ID, position=(400.0, 140.0))
        return graph

    def new_graph(self) -> None:
        if self.graph.nodes and (
            QMessageBox.question(self, "QNodes", "Discard the current graph and start a new one?")
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.scene.set_graph(self.default_graph())
        self._drop_stale_viewers()
        self.view.frame()

    def load_graph(self, data: dict) -> None:
        self.scene.set_graph(Graph.from_dict(data, self.registry))
        self._drop_stale_viewers()
        self.view.frame()
        missing = self.graph.missing_types()
        if missing:
            self.log_view.appendPlainText(
                "Missing node types (install their node packs): " + ", ".join(sorted(missing))
            )
        self.graph_changed()

    def open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open QNodes graph", "", "QNodes graph (*.qgn)")
        if path:
            with open(path, encoding="utf-8") as f:
                self.load_graph(json.load(f))

    def save_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save QNodes graph", "", "QNodes graph (*.qgn)")
        if path:
            if not path.lower().endswith(".qgn"):
                path += ".qgn"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.graph.to_dict(), f, indent=2)

    def write_to_project(self, *_):
        QgsProject.instance().writeEntry(PROJECT_SCOPE, "graph", json.dumps(self.graph.to_dict()))

    def read_from_project(self, *_):
        runtime.dispose(self.engine)  # cached results belong to the previous project
        self._last_run = None
        text, ok = QgsProject.instance().readEntry(PROJECT_SCOPE, "graph", "")
        if ok and text:
            self.load_graph(json.loads(text))
        else:
            self.scene.set_graph(self.default_graph())
