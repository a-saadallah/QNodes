"""Load Python nodes (see ``qnodes/sdk.py``) from folders of ``.py`` files.

Each file is run as its own module; every function decorated with ``@node`` becomes a
node type. A file that fails (syntax error, exception, bad declaration) is skipped with
an error message naming the file and line; the other files still load.

Graphs only store the node id, never code: a graph using a Python node needs the file
installed here (like a Processing script), and asks for trust before running it when it
comes from a project or a file.

Pure Python: no QGIS imports. The QGIS layer adds ``ctx.run`` (Processing) and the
main-thread option through `make_node_type`'s arguments.
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import inspect
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..sdk import SPEC_ATTR, NodeAPI, NodeSpec, SDKError
from .registry import NodeContext, NodeRegistry, NodeType, RunPolicy

MODULE_PREFIX = "qnodes_user_nodes."


@dataclass
class Loaded:
    path: str
    types: list[NodeType] = field(default_factory=list)
    error: str = ""


def _module_name(path: Path, digest: str) -> str:
    stem = "".join(c if c.isalnum() else "_" for c in path.stem)
    return f"{MODULE_PREFIX}{stem}_{digest[:10]}"


def _error_text(path: Path, exc: BaseException) -> str:
    """'file.py, line 12: NameError: ...' with the line in the user's file."""
    line = getattr(exc, "lineno", None) if isinstance(exc, SyntaxError) else None
    if line is None:
        for frame in reversed(traceback.extract_tb(exc.__traceback__)):
            if Path(frame.filename) == path:
                line = frame.lineno
                break
    where = f"{path.name}, line {line}" if line else path.name
    return f"{where}: {type(exc).__name__}: {exc}"


def _check_signature(spec: NodeSpec) -> None:
    try:
        params = inspect.signature(spec.fn).parameters
    except (TypeError, ValueError):
        return
    if any(p.kind == p.VAR_KEYWORD for p in params.values()):
        return
    names = list(params)
    if not names:
        raise SDKError(f"node '{spec.id}': the function must take ctx as its first argument")
    missing = [i.name for i in spec.inputs if i.name not in names[1:]]
    if missing:
        raise SDKError(f"node '{spec.id}': the function has no argument for input(s) {', '.join(missing)}")


def _outputs_of(spec: NodeSpec, result: Any) -> dict[str, Any]:
    names = [o.name for o in spec.outputs]
    if not names:
        return {}
    if isinstance(result, dict) and set(result) <= set(names) and (len(names) > 1 or names[0] in result):
        return dict(result)
    if len(names) == 1:
        return {names[0]: result}
    if isinstance(result, (tuple, list)) and len(result) == len(names):
        return dict(zip(names, result))
    raise SDKError(
        f"node '{spec.id}' has {len(names)} outputs: return a tuple of {len(names)} values "
        f"or a dict with {', '.join(names)}"
    )


Runner = Callable[[NodeContext, str, dict], dict]
Wrapper = Callable[[NodeSpec, Callable[[NodeContext, dict], dict]], Callable[[NodeContext, dict], dict]]


def make_node_type(
    spec: NodeSpec, digest: str, runner: Runner | None = None, wrap: Wrapper | None = None
) -> NodeType:
    """A node type that calls the function. digest: the file's hash (saving the file
    changes it, so cached results of the old code are not used). runner: ctx.run.
    wrap: the host's wrapper around compute (QGIS: values, main thread)."""
    inputs = [i.socket() for i in spec.inputs]
    outputs = [o.socket() for o in spec.outputs]
    for kind, sockets in (("inputs", inputs), ("outputs", outputs)):
        names = [x.name for x in sockets]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise SDKError(f"node '{spec.id}': two {kind} named '{dupes[0]}'")
    _check_signature(spec)

    def compute(ctx: NodeContext, values: dict[str, Any]) -> dict[str, Any]:
        args = {i.name: values.get(i.name) for i in inputs}
        return _outputs_of(spec, spec.fn(NodeAPI(ctx, runner), **args))

    version = int(hashlib.sha256(f"{digest}:{spec.version}".encode()).hexdigest()[:12], 16)
    return NodeType(
        id=spec.id,
        label=spec.label,
        category=spec.category or "Python",
        inputs=inputs,
        outputs=outputs,
        compute=wrap(spec, compute) if wrap is not None else compute,
        description=spec.description,
        default_policy=RunPolicy.MANUAL if spec.manual else RunPolicy.AUTO,
        platforms=spec.platforms,
        version=version,
        cache=spec.cache,
        full_only=spec.full_only,
    )


class _SourceLoader(importlib.machinery.SourceFileLoader):
    """Loads a node file from the bytes already read (and hashed), so the code that runs is
    the code the digest names, and never writes a .pyc next to the user's file."""

    def __init__(self, fullname: str, path: str, source: bytes) -> None:
        super().__init__(fullname, path)
        self._source = source

    def get_data(self, path):
        return self._source if path == self.path else super().get_data(path)

    def get_code(self, fullname):
        return compile(self._source, self.path, "exec")

    def set_data(self, *args, **kwargs) -> None:
        pass


def load_file(path: str | Path, runner: Runner | None = None, wrap: Wrapper | None = None) -> Loaded:
    path = Path(path)
    out = Loaded(str(path))
    try:
        source = path.read_bytes()
    except OSError as exc:
        out.error = f"{path.name}: cannot read it ({exc})"
        return out
    digest = hashlib.sha256(source).hexdigest()
    name = _module_name(path, digest)
    stale = name[: -len(digest[:10])]
    for old in [m for m in sys.modules if m.startswith(stale) and m != name]:
        del sys.modules[old]  # the module of an earlier version of this file
    try:
        spec = importlib.util.spec_from_file_location(
            name, path, loader=_SourceLoader(name, str(path), source)
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # dataclasses, pickling and tracebacks look modules up
        spec.loader.exec_module(module)  # the user's own node file, trusted by them
        specs = [
            v for v in list(module.__dict__.values()) if isinstance(getattr(v, SPEC_ATTR, None), NodeSpec)
        ]
        for fn in specs:
            out.types.append(make_node_type(getattr(fn, SPEC_ATTR), digest, runner, wrap))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - a failing user file is reported, not raised
        sys.modules.pop(name, None)
        out.types = []
        out.error = _error_text(path, exc)
    return out


def node_files(folder: str | Path) -> list[Path]:
    """The node files of a folder: *.py, not starting with _ or ., sorted by name."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("*.py") if p.is_file() and not p.name.startswith(("_", ".")))


def load_folders(
    folders: list[str | Path], runner: Runner | None = None, wrap: Wrapper | None = None
) -> tuple[list[tuple[NodeType, str]], list[str]]:
    """(node type, file) for every node in the folders, and error messages. A node id
    defined twice: the first one (folder order, then file name) wins."""
    found: list[tuple[NodeType, str]] = []
    errors: list[str] = []
    ids: dict[str, str] = {}
    for folder in folders:
        for path in node_files(folder):
            loaded = load_file(path, runner, wrap)
            if loaded.error:
                errors.append(loaded.error)
            for t in loaded.types:
                if t.id in ids:
                    errors.append(f"{path.name}: node id '{t.id}' is already used in {Path(ids[t.id]).name}")
                    continue
                ids[t.id] = str(path)
                found.append((t, str(path)))
    return found, errors


def install(
    registry: NodeRegistry, found: list[tuple[NodeType, str]], errors: list[str] | None = None
) -> list[str]:
    """Put the loaded types into the registry, replacing the Python nodes of the last load.
    A Python node may not take the id of a built-in node. Returns errors (added to `errors`)."""
    errors = errors if errors is not None else []
    for old in list(registry.python_nodes):
        registry.unregister(old)
    registry.python_nodes.clear()
    for node_type, path in found:
        if node_type.id in registry:
            errors.append(
                f"{Path(path).name}: node id '{node_type.id}' is a built-in node; choose another id"
            )
            continue
        registry.register(node_type)
        registry.python_nodes[node_type.id] = path
    return errors
