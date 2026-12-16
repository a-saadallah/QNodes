"""A workspace: the graphs of one QGIS project (or one file), with their names.

Stored as JSON in the project (`qnodes/graphs`). Older projects stored a
single graph (`qnodes/graph`); `unpack` reads that format too.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

WORKSPACE_FORMAT = "qnodes-workspace"
WORKSPACE_VERSION = 1
DEFAULT_NAME = "Graph"


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def unique_name(name: str, taken: list[str] | set[str]) -> str:
    """`name`, or `name 2`, `name 3`, ... if it is taken (case-insensitive)."""
    name = " ".join((name or "").split()) or DEFAULT_NAME
    lower = {t.lower() for t in taken}
    if name.lower() not in lower:
        return name
    base = re.sub(r"\s+\d+$", "", name) or DEFAULT_NAME
    n = 2
    while f"{base} {n}".lower() in lower:
        n += 1
    return f"{base} {n}"


def next_default_name(taken: list[str] | set[str]) -> str:
    """Graph 1, Graph 2, ...: the first free number."""
    lower = {t.lower() for t in taken}
    n = 1
    while f"{DEFAULT_NAME} {n}".lower() in lower:
        n += 1
    return f"{DEFAULT_NAME} {n}"


def pack(entries: list[dict[str, Any]], active: int = 0) -> dict[str, Any]:
    """entries: [{"id", "name", "graph": graph dict}, ...] in tab order."""
    return {
        "format": WORKSPACE_FORMAT,
        "version": WORKSPACE_VERSION,
        "active": max(0, min(active, len(entries) - 1)) if entries else 0,
        "graphs": [{"id": e["id"], "name": e["name"], "graph": e["graph"]} for e in entries],
    }


def unpack(data: Any) -> tuple[list[dict[str, Any]], int]:
    """(entries, active index) from a workspace dict or a single graph dict (old projects).

    Missing ids and duplicate names are repaired, so a hand-edited file still loads."""
    if not isinstance(data, dict):
        return [], 0
    if data.get("format") == WORKSPACE_FORMAT:
        raw = [g for g in data.get("graphs", []) if isinstance(g, dict) and isinstance(g.get("graph"), dict)]
        active = data.get("active", 0)
    elif data.get("format") == "qnodes-graph":
        raw = [{"name": (data.get("meta") or {}).get("name"), "graph": data}]
        active = 0
    else:
        return [], 0
    entries: list[dict[str, Any]] = []
    ids: set[str] = set()
    names: list[str] = []
    for g in raw:
        gid = str(g.get("id") or "")
        if not gid or gid in ids:
            gid = new_id()
        ids.add(gid)
        name = unique_name(g.get("name") or next_default_name(names), names)
        names.append(name)
        entries.append({"id": gid, "name": name, "graph": g["graph"]})
    active = active if isinstance(active, int) and 0 <= active < len(entries) else 0
    return entries, active
