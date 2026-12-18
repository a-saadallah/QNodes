"""QNodes Python node SDK: write your own nodes as plain Python functions.

Put a ``.py`` file in your node folder (QNodes › Python nodes › Open folder) or in the
``nodes`` folder of the team library, and decorate functions with ``@node``::

    from qnodes.sdk import INTEGER, VECTOR, Input, Output, node

    @node(
        "my.keep_largest",
        "Keep largest",
        category="My nodes",
        inputs=[Input("layer", VECTOR), Input("count", INTEGER, default=10, min=1)],
        outputs=[Output("layer", VECTOR)],
    )
    def keep_largest(ctx, layer, count):
        "The `count` features with the largest area."
        ...
        return result_layer

The function gets ``ctx`` (see `NodeAPI`) and one keyword argument per input. It returns
the value of its only output, a tuple of values in output order, or a dict by output name.
It runs in the background, on the preview data or on the full data. Results are cached:
it runs again only when an input changes or the file is saved. QNodes reloads the file as
soon as it is saved.

Pure Python: no QGIS imports here, so node files can be checked anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .core.sockets import SocketDef, SocketType

VECTOR = SocketType.VECTOR
RASTER = SocketType.RASTER
POINTCLOUD = SocketType.POINTCLOUD
MESH = SocketType.MESH
NUMBER = SocketType.NUMBER
INTEGER = SocketType.INTEGER
BOOL = SocketType.BOOL
STRING = SocketType.STRING
FIELD = SocketType.FIELD  # an expression evaluated per feature (from field nodes)
CRS = SocketType.CRS
EXTENT = SocketType.EXTENT
FILE = SocketType.FILE
ANY = SocketType.ANY

FILE_KINDS = {"open": "open_file", "save": "save_file", "folder": "folder"}
SPEC_ATTR = "__qnodes_node__"


class SDKError(ValueError):
    """A node declaration that cannot work (wrong type, unknown option, ...)."""


def _socket_type(value: Any, where: str) -> SocketType:
    try:
        return SocketType(value)
    except ValueError:
        names = ", ".join(t.name for t in SocketType)
        raise SDKError(f"{where}: unknown type {value!r} (use one of {names})") from None


@dataclass
class Input:
    """One input of a node: a socket, and a value field on the node when it is not linked.

    choices: a menu of texts (the value is the chosen text).
    min / max: limits of a number field.
    field_of / expression_of: the name of a layer input; the value is a field name of that
        layer (picked from a list) or an expression (with the expression builder).
    file: "open", "save" or "folder" for a FILE input (extension: e.g. "tif").
    multi: takes any number of links (the value is a list, in link order).
    advanced: shown under "Advanced" on the node.
    """

    name: str
    type: Any = SocketType.ANY
    label: str | None = None
    default: Any = None
    optional: bool = False
    choices: list[str] | None = None
    min: float | None = None
    max: float | None = None
    field_of: str | None = None
    expression_of: str | None = None
    file: str | None = None
    extension: str | None = None
    multiline: bool = False
    multi: bool = False
    advanced: bool = False

    def socket(self) -> SocketDef:
        if not isinstance(self.name, str) or not self.name.isidentifier():
            raise SDKError(f"input name {self.name!r} must be a Python name (it becomes an argument)")
        stype = _socket_type(self.type, f"input '{self.name}'")
        meta: dict[str, Any] = {}
        if self.choices is not None:
            meta["choices"] = [str(c) for c in self.choices]
            if self.default is None and self.choices:
                self.default = meta["choices"][0]
        for key in ("min", "max"):
            if getattr(self, key) is not None:
                meta[key] = getattr(self, key)
        if self.field_of:
            meta.update(widget="field", parent=self.field_of)
        if self.expression_of:
            meta.update(widget="expression", parent=self.expression_of)
        if self.file:
            if self.file not in FILE_KINDS:
                raise SDKError(f"input '{self.name}': file must be one of {', '.join(FILE_KINDS)}")
            meta["widget"] = FILE_KINDS[self.file]
        if self.extension:
            meta["extension"] = self.extension.lstrip(".")
        if self.multiline:
            meta["multiline"] = True
        if self.multi:
            meta["multi"] = True
        if self.advanced:
            meta["advanced"] = True
        if stype == SocketType.CRS:
            meta.setdefault("widget", "crs")
        elif stype == SocketType.EXTENT:
            meta.setdefault("widget", "extent")
        return SocketDef(self.name, stype, self.label, self.default, self.optional, meta)


@dataclass
class Output:
    name: str
    type: Any = SocketType.ANY
    label: str | None = None

    def socket(self) -> SocketDef:
        if not isinstance(self.name, str) or not self.name:
            raise SDKError(f"output name {self.name!r} must be a non-empty text")
        return SocketDef(self.name, _socket_type(self.type, f"output '{self.name}'"), self.label)


@dataclass
class NodeSpec:
    """What @node records on a function; the loader turns it into a node type."""

    id: str
    label: str
    fn: Callable[..., Any]
    category: str = "Python"
    inputs: list[Input] = field(default_factory=list)
    outputs: list[Output] = field(default_factory=list)
    description: str = ""
    manual: bool = False  # only runs when asked (slow nodes)
    full_only: bool = False  # never runs on preview data (writes files, sends data, ...)
    main_thread: bool = False  # QGIS: runs on the main thread, with the project available
    cache: bool = True
    version: int = 1
    platforms: tuple[str, ...] = ("windows", "linux", "macos")


def node(
    id: str,
    label: str | None = None,
    *,
    category: str = "Python",
    inputs: list[Input] | None = None,
    outputs: list[Output] | None = None,
    description: str | None = None,
    manual: bool = False,
    full_only: bool = False,
    main_thread: bool = False,
    cache: bool = True,
    version: int = 1,
    platforms: tuple[str, ...] | list[str] | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Make a function a QNodes node type.

    id: unique and stable, e.g. "myteam.clean_roads" (graphs refer to nodes by it).
    label: the name on the node (default: from the function name).
    category: where it shows in Add node (default "Python").
    manual: the node only runs when you click it or press Run (for slow nodes).
    full_only: never runs on preview data (e.g. it writes files).
    main_thread: run on QGIS's main thread, with the project (e.g. to read map themes).
        Slower, and QGIS waits for it, so only when needed.
    version: raise it to throw away cached results (saving the file also does).
    """
    if not isinstance(id, str) or not id.strip() or any(c.isspace() for c in id):
        raise SDKError(f"node id {id!r} must be a non-empty text without spaces")

    def wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
        spec = NodeSpec(
            id=id,
            label=label or fn.__name__.replace("_", " ").capitalize(),
            fn=fn,
            category=category,
            inputs=list(inputs or []),
            outputs=list(outputs or []),
            description=description if description is not None else (fn.__doc__ or "").strip(),
            manual=manual,
            full_only=full_only,
            main_thread=main_thread,
            cache=cache,
            version=version,
            platforms=tuple(platforms) if platforms else ("windows", "linux", "macos"),
        )
        setattr(fn, SPEC_ATTR, spec)
        return fn

    return wrap


class NodeAPI:
    """The `ctx` a Python node gets.

    is_preview: True on preview data (a sample), False on a full run.
    temp_dir: a folder for files the node writes (deleted with the run cache).
    log(text): a line in the QNodes log.
    progress(percent): the progress bar on the node.
    is_canceled(): True once the user pressed Stop; return early.
    run(algorithm_id, **parameters): run a Processing algorithm; returns its outputs by name,
        result layers as layer objects. E.g. ``ctx.run("native:buffer", INPUT=layer, DISTANCE=5)["OUTPUT"]``.
    context: the raw node context (sampling settings, resources), for advanced use.
    """

    def __init__(self, context: Any, runner: Callable[..., dict] | None = None) -> None:
        self.context = context
        self._runner = runner

    @property
    def is_preview(self) -> bool:
        return bool(self.context.is_preview)

    @property
    def temp_dir(self) -> str:
        return self.context.temp_dir

    @property
    def sampling(self) -> Any:
        return self.context.sampling

    def log(self, text: Any) -> None:
        self.context.log(str(text))

    def progress(self, percent: float) -> None:
        feedback = self.context.feedback
        if feedback is not None:
            feedback.setProgress(max(0.0, min(100.0, float(percent))))

    def is_canceled(self) -> bool:
        return self.context.is_canceled()

    def run(self, algorithm_id: str, **parameters: Any) -> dict[str, Any]:
        if self._runner is None:
            raise RuntimeError("ctx.run needs QGIS Processing")
        return self._runner(self.context, algorithm_id, parameters)


__all__ = [
    "ANY",
    "BOOL",
    "CRS",
    "EXTENT",
    "FIELD",
    "FILE",
    "INTEGER",
    "MESH",
    "NUMBER",
    "POINTCLOUD",
    "RASTER",
    "STRING",
    "VECTOR",
    "Input",
    "NodeAPI",
    "Output",
    "SDKError",
    "node",
]
