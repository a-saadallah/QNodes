"""The node group library: groups saved as files, offered in every graph.

A library is a list of folders (your own, and optionally a team folder) holding
``.qngroup`` files. Each file holds one group plus the groups it uses inside.
Adding a library group to a graph copies it into the graph file (like Blender's
"append"): the graph keeps working without the library, and editing the copy
never changes the file. Saving the group to the library again replaces the file.

Library groups show in the add-node search as node types ``grouplib:<group id>``;
adding one puts the group into the graph and a ``group:<id>`` node on the canvas.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .nodegroups import Group, add_groups, groups_used, socket_from_dict
from .sockets import SocketDef

FILE_FORMAT = "qnodes-group"
FILE_VERSION = 1
EXTENSION = ".qngroup"
LIBRARY_PREFIX = "grouplib:"


class LibraryError(Exception):
    pass


@dataclass
class Entry:
    id: str
    name: str
    path: str
    source: str  # which library folder: "My library", "Team library"
    data: dict[str, Any]
    inputs: list[SocketDef] = field(default_factory=list)
    outputs: list[SocketDef] = field(default_factory=list)

    @property
    def type_id(self) -> str:
        return LIBRARY_PREFIX + self.id

    @property
    def node_count(self) -> int:
        return sum(
            1 for n in self.data["group"].get("nodes", []) if not n["type"].startswith("qnodes.group_")
        )

    def uses(self) -> set[str]:
        """Ids of the groups this one uses inside (they come along)."""
        return set(self.data.get("groups", {}))


def library_id(type_id: str) -> str | None:
    return type_id[len(LIBRARY_PREFIX) :] if type_id.startswith(LIBRARY_PREFIX) else None


def file_data(root, gid: str) -> dict[str, Any]:
    """What a library file holds for group `gid` of a top graph."""
    group: Group = root.groups[gid]
    inner = [n.type_id for n in group.graph.nodes.values()]
    used = [g for g in groups_used(root.groups, inner) if g != gid]
    return {
        "format": FILE_FORMAT,
        "version": FILE_VERSION,
        "id": gid,
        "name": group.name,
        "group": group.to_dict(),
        "groups": {g: root.groups[g].to_dict() for g in used},
    }


def read_file(path: str, source: str = "") -> Entry:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise LibraryError(f"cannot read {path}: {exc}") from None
    if not isinstance(data, dict) or data.get("format") != FILE_FORMAT:
        raise LibraryError(f"{path} is not a QNodes group file")
    if int(data.get("version", 0)) > FILE_VERSION:
        raise LibraryError(f"{path} was saved by a newer QNodes")
    try:
        group = data["group"]
        return Entry(
            id=str(data["id"]),
            name=str(data.get("name") or group.get("name") or "Group"),
            path=path,
            source=source,
            data=data,
            inputs=[socket_from_dict(s) for s in group.get("inputs", [])],
            outputs=[socket_from_dict(s) for s in group.get("outputs", [])],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise LibraryError(f"{path} is damaged: {exc}") from None


def file_name(name: str) -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .") or "group"
    return stem + EXTENSION


class Library:
    """Group files in a few folders, re-read when a folder changes."""

    def __init__(self, folders: list[tuple[str, str]] | None = None) -> None:
        self.folders = [(label, path) for label, path in (folders or []) if path]
        self.errors: list[str] = []
        self._cache: tuple[Any, list[Entry]] | None = None

    def _stamp(self) -> tuple:
        stamp = []
        for _, folder in self.folders:
            try:
                files = sorted(
                    (e.name, e.stat().st_mtime) for e in os.scandir(folder) if e.name.endswith(EXTENSION)
                )
            except OSError:
                files = []
            stamp.append((folder, tuple(files)))
        return tuple(stamp)

    def entries(self) -> list[Entry]:
        """Every group in the library; the first folder wins when two hold the same group."""
        stamp = self._stamp()
        if self._cache is not None and self._cache[0] == stamp:
            return self._cache[1]
        found: dict[str, Entry] = {}
        self.errors = []
        for label, folder in self.folders:
            if not os.path.isdir(folder):
                continue
            for name in sorted(os.listdir(folder)):
                if not name.endswith(EXTENSION):
                    continue
                try:
                    entry = read_file(os.path.join(folder, name), label)
                except LibraryError as exc:
                    self.errors.append(str(exc))
                    continue
                found.setdefault(entry.id, entry)
        entries = sorted(found.values(), key=lambda e: e.name.lower())
        self._cache = (stamp, entries)
        return entries

    def get(self, gid: str) -> Entry | None:
        return next((e for e in self.entries() if e.id == gid), None)

    def save(self, root, gid: str, folder: str, overwrite: bool = False) -> str:
        """Write group `gid` to `folder`; returns the file. A file of the same group is
        replaced; another group's file of the same name only with `overwrite`."""
        os.makedirs(folder, exist_ok=True)
        data = file_data(root, gid)
        existing = next(
            (
                e
                for e in self.entries()
                if e.id == gid and os.path.dirname(e.path) == os.path.normpath(folder)
            ),
            None,
        )
        path = existing.path if existing else os.path.join(folder, file_name(data["name"]))
        if existing is None and os.path.exists(path) and not overwrite:
            raise FileExistsError(path)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)  # never a half-written library file
        if existing is not None and os.path.basename(path) != file_name(data["name"]):
            # renamed group: the file follows the name, unless that name is taken
            renamed = os.path.join(folder, file_name(data["name"]))
            if not os.path.exists(renamed):
                os.replace(path, renamed)
                path = renamed
        self._cache = None
        changed()
        return path


def add_to_graph(root, entry: Entry) -> str:
    """Copy a library group (and the groups it uses) into a top graph; returns the group id.
    A graph that already has this group keeps its own copy."""
    add_groups(root, {entry.id: entry.data["group"], **entry.data.get("groups", {})})
    return entry.id


# The library offered in the add-node search; set by the host (QGIS settings).
_library = Library()


_listeners: list[Callable[[], None]] = []


def set_library(library: Library) -> None:
    global _library
    _library = library
    changed()


def add_listener(fn: Callable[[], None]) -> None:
    """`fn()` is called when the library changes (a group saved, other folders)."""
    if fn not in _listeners:
        _listeners.append(fn)


def remove_listener(fn: Callable[[], None]) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def changed() -> None:
    for fn in list(_listeners):
        with contextlib.suppress(Exception):  # a listener must never break saving
            fn()


def current() -> Library:
    return _library
