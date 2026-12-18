"""Node type definitions and the registry that holds them."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from .sockets import SocketDef


class RunPolicy(str, Enum):
    AUTO = "auto"  # re-evaluated live on change (preview data only)
    MANUAL = "manual"  # only when the user presses Run (heavy / external nodes)


def current_platform() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


@dataclass
class NodeContext:
    """What a node's compute function receives besides its inputs."""

    sampling: Any  # SamplingSettings
    is_preview: bool
    temp_dir: str
    feedback: Any = None  # QgsProcessingFeedback-like: setProgress, isCanceled, pushInfo
    config: dict[str, Any] = field(default_factory=dict)  # user settings (tool paths)
    node_id: str = ""
    # Per-run objects prepared by the host (QGIS: thread-safe layer copies,
    # transform context). Not part of the cache key.
    resources: dict[str, Any] = field(default_factory=dict)

    def is_canceled(self) -> bool:
        return bool(self.feedback is not None and self.feedback.isCanceled())

    def log(self, message: str) -> None:
        if self.feedback is not None:
            self.feedback.pushInfo(message)


ComputeFn = Callable[[NodeContext, dict[str, Any]], dict[str, Any]]


@dataclass
class NodeType:
    id: str  # globally unique, e.g. "native:buffer" or "cc.sor_filter"
    label: str
    category: str
    inputs: list[SocketDef]
    outputs: list[SocketDef]
    compute: ComputeFn
    description: str = ""
    default_policy: RunPolicy = RunPolicy.AUTO
    is_source: bool = False  # sampling is applied here
    platforms: tuple[str, ...] = ("windows", "linux", "macos")
    version: int = 1  # bump when compute behaviour changes (invalidates caches)
    cache: bool = True  # False: always recompute (e.g. viewers handing out fresh copies)
    is_output: bool = False  # a run target: viewers, exports (what the graph is run for)
    full_only: bool = False  # never runs on preview data (e.g. writing files)

    def input(self, name: str) -> SocketDef:
        for s in self.inputs:
            if s.name == name:
                return s
        raise KeyError(f"{self.id}: no input '{name}'")

    def output(self, name: str) -> SocketDef:
        for s in self.outputs:
            if s.name == name:
                return s
        raise KeyError(f"{self.id}: no output '{name}'")

    @property
    def is_sink(self) -> bool:
        """Runs are made for these nodes: outputs, and nodes without outputs (side effects)."""
        return self.is_output or not self.outputs

    @property
    def available(self) -> bool:
        return current_platform() in self.platforms


class NodeRegistry:
    def __init__(self) -> None:
        self._types: dict[str, NodeType] = {}
        self.manifests: dict[str, Any] = {}  # tool node id -> ToolManifest (for the settings dialog)
        self.python_nodes: dict[str, str] = {}  # Python node id -> its file (core/pynodes.py)
        # Preview sampling of what a node without inputs makes (random points, grids):
        # (ctx, node_type, outputs) -> outputs. Set by the host (QGIS); None: not sampled.
        self.output_sampler: Callable[[NodeContext, NodeType, dict[str, Any]], dict[str, Any]] | None = None

    def register(self, node_type: NodeType, replace: bool = False) -> None:
        if node_type.id in self._types and not replace:
            raise ValueError(f"node type '{node_type.id}' already registered")
        self._types[node_type.id] = node_type

    def unregister(self, type_id: str) -> None:
        self._types.pop(type_id, None)

    def get(self, type_id: str) -> NodeType:
        try:
            return self._types[type_id]
        except KeyError:
            raise KeyError(f"unknown node type '{type_id}'") from None

    def __contains__(self, type_id: str) -> bool:
        return type_id in self._types

    def __iter__(self):
        return iter(self._types.values())

    def __len__(self) -> int:
        return len(self._types)

    def categories(self) -> dict[str, list[NodeType]]:
        out: dict[str, list[NodeType]] = {}
        for t in self._types.values():
            out.setdefault(t.category, []).append(t)
        return out
