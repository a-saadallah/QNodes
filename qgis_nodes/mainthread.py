"""Run a function on the main thread from a background run, and wait for it.

Some Processing algorithms must run on the main thread (QGIS flags them
"NoThreading": layouts, some exports) or need the project (layouts, map
themes, layers chosen in a settings widget). Runs happen in a QgsTask, so
those calls are handed to the main thread, which is idle while a run is in
progress. The worker waits in short steps and gives up when the run is
canceled, so closing QGIS during such a call cannot deadlock.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from qgis.PyQt.QtCore import QObject, QThread, pyqtSignal


class Canceled(Exception):
    pass


class _Job:
    def __init__(self, fn: Callable[[], Any]) -> None:
        self.fn = fn
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.started = False
        self.abandoned = False
        self.result: Any = None
        self.error: BaseException | None = None

    def run(self) -> None:
        with self.lock:
            if self.abandoned:
                return
            self.started = True
        try:
            self.result = self.fn()
        except BaseException as exc:  # handed back to the worker
            self.error = exc
        finally:
            self.done.set()


class _Runner(QObject):
    job = pyqtSignal(object)

    def __init__(self) -> None:
        super().__init__()
        self.job.connect(self._run)  # queued when emitted from another thread

    def _run(self, job: _Job) -> None:
        job.run()


_runner: _Runner | None = None


def init() -> None:
    """Call once on the main thread (when the registry is built)."""
    global _runner
    if _runner is None:
        _runner = _Runner()


def on_main_thread() -> bool:
    return _runner is None or QThread.currentThread() == _runner.thread()


def call(fn: Callable[[], Any], feedback: Any = None) -> Any:
    """Run `fn` on the main thread and return its result (or raise its error)."""
    if on_main_thread():
        return fn()
    job = _Job(fn)
    _runner.job.emit(job)
    while not job.done.wait(0.1):
        if feedback is not None and feedback.isCanceled():
            with job.lock:
                if not job.started:
                    job.abandoned = True
                    raise Canceled("canceled")
            # Already running on the main thread: let it finish.
    if job.error is not None:
        raise job.error
    return job.result
