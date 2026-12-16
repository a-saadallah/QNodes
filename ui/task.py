"""Runs a graph evaluation in the background with QgsTask."""

from __future__ import annotations

import time

from qgis.core import QgsProcessingFeedback, QgsTask
from qgis.PyQt.QtCore import Qt, pyqtSignal

from ..core.engine import Engine, RunMode
from ..core.graph import Graph
from ..core.sampling import SamplingSettings
from ..qgis_nodes import runtime


class _Feedback(QgsProcessingFeedback):
    """Forwards log lines from the worker thread to the task's signal."""

    def __init__(self, task: GraphTask) -> None:
        super().__init__()
        self._task = task

    def pushInfo(self, info: str) -> None:  # noqa: N802 (Qt naming)
        super().pushInfo(info)
        if not info.startswith("Results: {"):  # Processing's raw result dicts are noise here
            self._task.log.emit(info)

    def reportError(self, error: str, fatalError: bool = False) -> None:  # noqa: N802,N803
        super().reportError(error, fatalError)
        self._task.log.emit(f"ERROR: {error}")


class GraphTask(QgsTask):
    """Progress: the task's own progress (also shown by QGIS's task manager) is the
    share of the run done: finished nodes plus the running node's own percentage.
    The signals below are emitted from the worker thread; Qt queues them to the UI."""

    log = pyqtSignal(str)
    nodeStarted = pyqtSignal(str, int, int)  # noqa: N815  node id, index, total
    nodeProgress = pyqtSignal(str, float)  # noqa: N815  node id, 0-100
    nodeDone = pyqtSignal(str, object)  # noqa: N815  node id, NodeResult

    def __init__(
        self,
        engine: Engine,
        graph_data: dict,
        mode: RunMode,
        sampling: SamplingSettings,
        targets: list[str] | None = None,
        resources: dict | None = None,
        unchanged: dict[str, str] | None = None,
    ) -> None:
        label = {RunMode.AUTO: "live preview", RunMode.PREVIEW: "preview", RunMode.FULL: "full run"}[mode]
        super().__init__(f"QNodes: {label}", QgsTask.Flag.CanCancel)
        self.engine = engine
        # Work on a snapshot so edits in the UI during the run are harmless.
        self.graph = Graph.from_dict(graph_data, engine.registry)
        self.mode = mode
        self.sampling = sampling
        self.targets = targets
        self.unchanged = unchanged or {}
        self.scope_all = False  # True: the run covers every output of the graph
        self.tab = None  # the dock's GraphTab this run belongs to
        self.resources = resources or {}  # prepared in the main thread (runtime.prepare_resources)
        self.results = {}
        self.seconds = 0.0
        self.feedback = _Feedback(self)
        self._current: str | None = None
        self._index, self._total, self._last_emit = 0, 1, -1.0
        # Direct: computed in the thread that reports progress, without waiting for the UI.
        self.feedback.progressChanged.connect(self._node_progress, Qt.ConnectionType.DirectConnection)

    def run(self) -> bool:
        start = time.perf_counter()
        try:
            self.results = self.engine.evaluate(
                self.graph,
                self.targets,
                self.mode,
                self.sampling,
                self.feedback,
                resources=self.resources,
                input_hook=runtime.adopt,
                unchanged=self.unchanged,
                on_node=self._node_started,
                on_result=self._node_done,
            )
        finally:
            runtime.release(self.engine, self.results, self.resources)
        self.seconds = time.perf_counter() - start
        return not self.isCanceled()

    def _sync_cancel(self) -> None:
        """A stop from QGIS's task manager (the × in its status bar) reaches the nodes too."""
        if self.isCanceled() and not self.feedback.isCanceled():
            self.feedback.cancel()

    def _node_started(self, node_id: str, index: int, total: int) -> None:
        self._sync_cancel()
        self._current, self._index, self._total, self._last_emit = node_id, index, max(total, 1), -1.0
        self.setProgress(100.0 * index / self._total)
        self.nodeStarted.emit(node_id, index, total)

    def _node_progress(self, percent: float) -> None:
        self._sync_cancel()
        node_id = self._current
        if node_id is None:
            return
        percent = max(0.0, min(100.0, float(percent)))
        if abs(percent - self._last_emit) < 1.0 and percent < 100.0:
            return  # at most ~100 updates per node
        self._last_emit = percent
        self.setProgress(100.0 * (self._index + percent / 100.0) / self._total)
        self.nodeProgress.emit(node_id, percent)

    def _node_done(self, node_id: str, result) -> None:
        if node_id == self._current:
            self._current = None
        self.setProgress(100.0 * (self._index + 1) / self._total)
        self.nodeDone.emit(node_id, result)

    @property
    def current_node(self) -> str | None:
        """The node being computed right now (None between nodes)."""
        return self._current

    def cancel(self) -> None:
        """Ask the run to stop. Nodes check this often: Processing between features,
        external tools every 0.1 s (they are killed with their child processes).
        Results finished before the stop stay cached and are reused next time."""
        self.feedback.cancel()
        super().cancel()
