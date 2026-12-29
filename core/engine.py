"""Graph evaluation: lazy, cached, sampling-aware.

Each node's result is cached under a hash of
(node type + version, input values, upstream hashes, sampling key).
Changing one parameter therefore re-runs only that node and what follows it,
and preview results never get mixed up with full results.

Live runs also remember failures: a node that failed is not retried while
nothing that feeds it changes (explicit runs always retry).
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from .graph import Graph
from .registry import NodeContext, NodeRegistry, RunPolicy
from .sampling import SamplingSettings
from .sockets import SocketType

# Outputs a preview sample can be taken of.
LAYER_SOCKETS = {SocketType.VECTOR, SocketType.RASTER, SocketType.POINTCLOUD}
# resources[SOURCE_STATE_KEY][node_id]: the state of the data a node reads from outside the graph
# (a layer's edits, filter and file). Part of the node's cache key, so changed data runs again.
SOURCE_STATE_KEY = "source_state"


class RunMode(str, Enum):
    AUTO = "auto"  # live update: preview data, stops at MANUAL nodes
    PREVIEW = "preview"  # user pressed "Run preview": preview data, runs everything
    FULL = "full"  # user pressed "Run full": all data, runs everything


class Status(str, Enum):
    OK = "ok"
    CACHED = "cached"
    BLOCKED = "blocked"  # manual node not run in AUTO mode
    SKIPPED = "skipped"  # an upstream node did not produce a result
    ERROR = "error"
    UNAVAILABLE = "unavailable"  # node type missing or not supported on this OS
    CANCELED = "canceled"


@dataclass
class NodeResult:
    status: Status
    outputs: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    seconds: float = 0.0
    cache_key: str | None = None
    sampling_label: str = ""

    @property
    def has_outputs(self) -> bool:
        return self.status in (Status.OK, Status.CACHED)


class ResultCache:
    """Small LRU cache: cache_key -> outputs."""

    def __init__(self, max_entries: int = 256) -> None:
        self.max_entries = max_entries
        self._data: OrderedDict[str, tuple[dict[str, Any], float]] = OrderedDict()

    def get(self, key: str) -> tuple[dict[str, Any], float] | None:
        item = self._data.get(key)
        if item is not None:
            self._data.move_to_end(key)
        return item

    def put(self, key: str, outputs: dict[str, Any], seconds: float) -> None:
        self._data[key] = (outputs, seconds)
        self._data.move_to_end(key)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()

    def entries(self) -> list[tuple[dict[str, Any], float]]:
        return list(self._data.values())

    def __len__(self) -> int:
        return len(self._data)


def _stable(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=repr, separators=(",", ":"))


class Engine:
    def __init__(
        self,
        registry: NodeRegistry,
        cache: ResultCache | None = None,
        temp_dir: str | None = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.registry = registry
        self.cache = cache or ResultCache()
        self.failures: OrderedDict[str, tuple[str, float]] = OrderedDict()  # cache_key -> (error, seconds)
        self.temp_dir = temp_dir or tempfile.mkdtemp(prefix="qnodes_")
        self.config = config or {}

    def evaluate(
        self,
        graph: Graph,
        targets: list[str] | None = None,
        mode: RunMode = RunMode.AUTO,
        sampling: SamplingSettings | None = None,
        feedback: Any = None,
        resources: dict[str, Any] | None = None,
        input_hook: Callable[[Any], Any] | None = None,
        unchanged: dict[str, str] | None = None,
        on_node: Callable[[str, int, int], None] | None = None,
        on_result: Callable[[str, NodeResult], None] | None = None,
    ) -> dict[str, NodeResult]:
        """Evaluate the nodes `targets` need (default: every node).

        `resources` is handed to every node (NodeContext.resources).
        `input_hook` is applied to every value passed along a link; the QGIS
        layer uses it to adopt layers into the worker thread.
        `unchanged` maps node ids to the cache key of a result the caller still
        holds (e.g. a viewer's layer on the map). Such a node is not run again
        while its key stays the same, even if its type is not cached; it is
        reported CACHED without outputs.
        `on_node(node_id, index, total)` is called before each node is looked at,
        `on_result(node_id, result)` as soon as it has a result (progress display).
        """
        unchanged = unchanged or {}
        resources = resources if resources is not None else {}  # one dict shared by all nodes
        if mode == RunMode.FULL or sampling is None:
            sampling = SamplingSettings.full()
        is_preview = not sampling.is_full
        sampling_key = sampling.cache_key()

        results: dict[str, NodeResult] = {}
        hashes: dict[str, str] = {}
        sampled: set[str] = set()  # nodes whose data is (based on) a preview sample
        sample_outputs = self.registry.output_sampler if is_preview else None
        canceled = False

        order = graph.topological_order(targets)
        previous: str | None = None

        def report(nid: str | None) -> None:
            if on_result is not None and nid is not None and nid in results:
                on_result(nid, results[nid])

        for index, node_id in enumerate(order):
            report(previous)  # every branch below ends with `continue`
            previous = node_id
            if on_node is not None:
                on_node(node_id, index, len(order))
            node = graph.nodes[node_id]

            if canceled or (feedback is not None and feedback.isCanceled()):
                canceled = True
                results[node_id] = NodeResult(Status.CANCELED)
                continue

            if node.type_id not in self.registry:
                results[node_id] = NodeResult(Status.UNAVAILABLE, error=f"missing node type '{node.type_id}'")
                continue
            node_type = self.registry.get(node.type_id)
            if not node_type.available:
                results[node_id] = NodeResult(Status.UNAVAILABLE, error="not available on this platform")
                continue

            # Gather inputs and the hash parts.
            incoming: dict[str, list] = {}
            for lnk in graph.incoming(node_id):
                incoming.setdefault(lnk.to_socket, []).append(lnk)
            inputs: dict[str, Any] = {}
            hash_inputs: dict[str, Any] = {}
            blocked_by_upstream = False
            for sdef in node_type.inputs:
                links = incoming.get(sdef.name)
                if links:
                    values, parts = [], []
                    for link in links:
                        up = results.get(link.from_node)
                        if up is None or not up.has_outputs:
                            blocked_by_upstream = True
                            break
                        value = up.outputs.get(link.from_socket)
                        values.append(input_hook(value) if input_hook is not None else value)
                        parts.append([hashes[link.from_node], link.from_socket])
                    if blocked_by_upstream:
                        break
                    inputs[sdef.name] = values if sdef.multi else values[0]
                    hash_inputs[sdef.name] = ["link", parts]
                else:
                    value = node.values.get(sdef.name, sdef.default)
                    if sdef.multi and value is not None and not isinstance(value, list):
                        value = [value]
                    inputs[sdef.name] = value
                    hash_inputs[sdef.name] = ["value", value]
            if blocked_by_upstream:
                results[node_id] = NodeResult(Status.SKIPPED)
                continue

            missing = [
                s.display_name
                for s in node_type.inputs
                if not s.optional and inputs.get(s.name) in (None, [], "")
            ]
            if missing:
                results[node_id] = NodeResult(Status.ERROR, error=f"Please set: {', '.join(missing)}")
                continue

            # Preview data comes from layer inputs, and from nodes that make data out of
            # nothing (random points, grids): their layer outputs are sampled after the run.
            samples_here = is_preview and (
                (node_type.is_source and not inputs.get("ignore_sampling"))
                or (
                    sample_outputs is not None
                    and not incoming
                    and not node_type.is_output
                    and any(o.type in LAYER_SOCKETS for o in node_type.outputs)
                )
            )
            if samples_here or any(lnk.from_node in sampled for lnk in graph.incoming(node_id)):
                sampled.add(node_id)
            label = sampling.label() if node_id in sampled else ""

            key_parts = {
                "type": node_type.id,
                "v": node_type.version,
                "muted": node.muted,
                "inputs": hash_inputs,
                "sampling": sampling_key,
            }
            source_state = resources.get(SOURCE_STATE_KEY, {}).get(node_id)
            if source_state is not None:
                key_parts["source"] = source_state
            key = hashlib.sha256(_stable(key_parts).encode()).hexdigest()
            hashes[node_id] = key

            cached = self.cache.get(key) if node_type.cache else None
            if cached is not None:
                results[node_id] = NodeResult(
                    Status.CACHED,
                    cached[0],
                    seconds=cached[1],
                    cache_key=key,
                    sampling_label=label,
                )
                continue

            if unchanged.get(node_id) == key:
                results[node_id] = NodeResult(Status.CACHED, cache_key=key, sampling_label=label)
                continue

            if node_type.full_only and is_preview:
                results[node_id] = NodeResult(
                    Status.BLOCKED, error="Runs only with 'Run full' (never on preview data)", cache_key=key
                )
                continue

            if mode == RunMode.AUTO and graph.effective_policy(node_id) == RunPolicy.MANUAL:
                results[node_id] = NodeResult(Status.BLOCKED, cache_key=key)
                continue

            failed = self.failures.get(key) if mode == RunMode.AUTO else None
            if failed is not None:
                results[node_id] = NodeResult(Status.ERROR, error=failed[0], seconds=failed[1], cache_key=key)
                continue

            if node.muted:
                outputs = self._bypass(node_type, inputs)
                results[node_id] = NodeResult(Status.OK, outputs, cache_key=key, sampling_label=label)
                continue

            ctx = NodeContext(
                sampling=sampling,
                is_preview=is_preview,
                temp_dir=self.temp_dir,
                feedback=feedback,
                config=self.config,
                node_id=node_id,
                resources=resources,
            )
            start = time.perf_counter()
            try:
                outputs = node_type.compute(ctx, inputs) or {}
            except Exception as exc:  # node errors must never break the editor
                if feedback is not None and feedback.isCanceled():
                    canceled = True
                    results[node_id] = NodeResult(Status.CANCELED)
                    continue
                error, seconds = f"{type(exc).__name__}: {exc}", time.perf_counter() - start
                self._remember_failure(key, error, seconds)
                results[node_id] = NodeResult(Status.ERROR, error=error, seconds=seconds, cache_key=key)
                continue
            if feedback is not None and feedback.isCanceled():
                # A node may return early when canceled: its result is not trusted or cached.
                canceled = True
                results[node_id] = NodeResult(Status.CANCELED)
                continue
            if samples_here and not node_type.is_source:
                try:
                    outputs = sample_outputs(ctx, node_type, outputs)
                except Exception as exc:
                    error = f"Could not take the preview sample: {type(exc).__name__}: {exc}"
                    results[node_id] = NodeResult(Status.ERROR, error=error, cache_key=key)
                    continue
            seconds = time.perf_counter() - start
            self.failures.pop(key, None)
            if node_type.cache:
                self.cache.put(key, outputs, seconds)
            results[node_id] = NodeResult(
                Status.OK, outputs, seconds=seconds, cache_key=key, sampling_label=label
            )

        report(previous)
        return results

    def _remember_failure(self, key: str, error: str, seconds: float) -> None:
        self.failures[key] = (error, seconds)
        self.failures.move_to_end(key)
        while len(self.failures) > 256:
            self.failures.popitem(last=False)

    @staticmethod
    def _bypass(node_type, inputs: dict[str, Any]) -> dict[str, Any]:
        """Muted node: each output takes the first input of the same type."""
        out: dict[str, Any] = {}
        for o in node_type.outputs:
            for i in node_type.inputs:
                if i.type == o.type:
                    out[o.name] = inputs.get(i.name)
                    break
        return out


def total_seconds(results: dict[str, NodeResult]) -> float:
    return sum(r.seconds for r in results.values() if r.has_outputs)
