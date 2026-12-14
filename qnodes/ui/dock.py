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
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..core.engine import Engine, RunMode, Status
from ..core.graph import Graph
from ..core.sampling import SamplingMode, SamplingSettings, estimate_full_runtime
from ..qgis_nodes.io_nodes import VIEWER_TYPE_ID
from .editor import NodeScene, NodeView
from .task import GraphTask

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
        self.graph = Graph(registry)
        self.task: GraphTask | None = None
        self.viewer_layers: dict[str, str] = {}  # viewer node id -> preview layer id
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
        self.open_btn = QPushButton("Open…")
        self.save_btn = QPushButton("Save…")
        for w in (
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
        bar.addWidget(self.open_btn)
        bar.addWidget(self.save_btn)
        layout.addLayout(bar)

        split = QSplitter(Qt.Orientation.Vertical)
        self.scene = NodeScene(self)
        self.view = NodeView(self.scene)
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
        self.open_btn.clicked.connect(self.open_file)
        self.save_btn.clicked.connect(self.save_file)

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

    def run(self, mode: RunMode) -> None:
        if self.task is not None:
            self.cancel()
        self.engine.config = tool_config()
        sampling = self.sampling()
        self.task = GraphTask(self.engine, self.graph.to_dict(), mode, sampling)
        self.task.log.connect(self.log_view.appendPlainText)
        task = self.task
        task.taskCompleted.connect(lambda: self._finished(task))
        task.taskTerminated.connect(lambda: self._finished(task))
        self.cancel_btn.setEnabled(True)
        self.status.setText(f"Running {mode.value} ({sampling.label() or 'full data'})…")
        QgsApplication.taskManager().addTask(task)

    def cancel(self) -> None:
        if self.task is not None:
            self.task.cancel()
            self.task = None
        self.cancel_btn.setEnabled(False)

    def _finished(self, task: GraphTask) -> None:
        if task is self.task:
            self.task = None
            self.cancel_btn.setEnabled(False)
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
            msg += f" · {blocked} manual node(s) waiting for Run"
        self.status.setText(msg)
        # TODO(phase 1): push per-node status/badges into the editor items.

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
            if project.mapLayer(layer.id()) is not None:
                layer = layer.clone()  # never move the user's own layers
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

    def load_graph(self, data: dict) -> None:
        self.graph = Graph.from_dict(data, self.registry)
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
        text, ok = QgsProject.instance().readEntry(PROJECT_SCOPE, "graph", "")
        if ok and text:
            self.load_graph(json.loads(text))
        else:
            self.graph = Graph(self.registry)
