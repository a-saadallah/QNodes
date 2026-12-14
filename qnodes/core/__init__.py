"""QNodes core: graph model, evaluation engine, sampling and external tools.

Nothing in this package imports QGIS, so it can be tested with plain pytest.
"""

from .engine import Engine, NodeResult, ResultCache, RunMode, Status
from .graph import Graph, GraphError, Link, Node
from .registry import NodeContext, NodeRegistry, NodeType, RunPolicy
from .sampling import SamplingMode, SamplingSettings
from .sockets import SocketDef, SocketType, can_connect

__all__ = [
    "Engine",
    "NodeResult",
    "ResultCache",
    "RunMode",
    "Status",
    "Graph",
    "GraphError",
    "Link",
    "Node",
    "NodeContext",
    "NodeRegistry",
    "NodeType",
    "RunPolicy",
    "SamplingMode",
    "SamplingSettings",
    "SocketDef",
    "SocketType",
    "can_connect",
]
