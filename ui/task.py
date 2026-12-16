"""Runs a graph evaluation in the background with QgsTask."""

from __future__ import annotations

import time

from qgis.core import QgsProcessingFeedback, QgsTask
from qgis.PyQt.QtCore import pyqtSignal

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
    log = pyqtSignal(str)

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
        self.feedback.progressChanged.connect(self.setProgress)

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
            )
        finally:
            runtime.release(self.engine, self.results, self.resources)
        self.seconds = time.perf_counter() - start
        return not self.isCanceled()

    def cancel(self) -> None:
        self.feedback.cancel()
        super().cancel()
