"""External tools described by a manifest file (YAML or JSON).

A node pack is a folder of manifests. Each manifest turns a command-line tool
(SNAP gpt, CloudCompare, PDAL, WhiteboxTools, ...) into a node type, without
writing Python.

Security rules:
- Executables come from the manifest (installed locally by the user) and from
  local settings (`{config.*}`), never from a graph file.
- The command is built as an argument list and run without a shell.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .registry import NodeContext, NodeType, RunPolicy, current_platform
from .sockets import SocketDef, SocketType

DATA_TYPES = {SocketType.VECTOR, SocketType.RASTER, SocketType.POINTCLOUD, SocketType.MESH, SocketType.FILE}
PLATFORMS = ("windows", "linux", "macos")


class ManifestError(Exception):
    pass


class IOAdapter:
    """Moves data between nodes and files.

    The core version only understands plain file paths. The QGIS layer
    provides one that exports layers to the formats a tool accepts and
    loads result files back as layers.
    """

    def to_file(self, value: Any, sdef: SocketDef, ctx: NodeContext) -> str:
        if isinstance(value, (str, os.PathLike)):
            return os.fspath(value)
        source = getattr(value, "source", None)
        if callable(source):
            return source()
        raise ManifestError(f"cannot pass a {type(value).__name__} to an external tool")

    def from_file(self, path: str, sdef: SocketDef, ctx: NodeContext) -> Any:
        return path


@dataclass
class ToolManifest:
    id: str
    label: str
    category: str
    command: str
    executable: dict[str, str]  # platform -> path template
    inputs: list[SocketDef]
    outputs: list[SocketDef]
    description: str = ""
    policy: RunPolicy = RunPolicy.MANUAL
    success_codes: tuple[int, ...] = (0,)
    progress_regex: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    version: int = 1
    path: str | None = None  # where the manifest was loaded from

    @property
    def platforms(self) -> tuple[str, ...]:
        return tuple(p for p in PLATFORMS if p in self.executable)


def _socket_from_spec(name: str, spec: dict[str, Any]) -> SocketDef:
    try:
        stype = SocketType(spec["type"])
    except (KeyError, ValueError):
        raise ManifestError(f"socket '{name}': invalid or missing type") from None
    meta = {k: v for k, v in spec.items() if k not in ("type", "label", "default", "optional")}
    fmt = meta.get("format")
    if isinstance(fmt, str):
        meta["format"] = [fmt]
    return SocketDef(
        name=name,
        type=stype,
        label=spec.get("label"),
        default=spec.get("default"),
        optional=bool(spec.get("optional", False)),
        meta=meta,
    )


def parse_manifest(data: dict[str, Any], path: str | None = None) -> ToolManifest:
    for key in ("id", "command", "executable"):
        if key not in data:
            raise ManifestError(f"manifest missing '{key}'")
    exe = data["executable"]
    if isinstance(exe, str):
        exe = {p: exe for p in PLATFORMS}
    elif isinstance(exe, dict):
        unknown = set(exe) - set(PLATFORMS)
        if unknown:
            raise ManifestError(f"unknown platform(s): {', '.join(sorted(unknown))}")
    else:
        raise ManifestError("'executable' must be a string or a platform mapping")

    inputs = [_socket_from_spec(n, s) for n, s in (data.get("inputs") or {}).items()]
    outputs = [_socket_from_spec(n, s) for n, s in (data.get("outputs") or {}).items()]
    names = [s.name for s in inputs + outputs]
    if len(names) != len(set(names)):
        raise ManifestError("input and output names must be unique")
    for o in outputs:
        if o.type in DATA_TYPES and not o.meta.get("format"):
            raise ManifestError(f"output '{o.name}' needs a 'format'")

    return ToolManifest(
        id=data["id"],
        label=data.get("label", data["id"]),
        category=data.get("category", "External"),
        command=data["command"],
        executable=exe,
        inputs=inputs,
        outputs=outputs,
        description=data.get("description", ""),
        policy=RunPolicy(data.get("policy", "manual")),
        success_codes=tuple(data.get("success_codes", [0])),
        progress_regex=data.get("progress_regex"),
        env={str(k): str(v) for k, v in (data.get("env") or {}).items()},
        version=int(data.get("version", 1)),
        path=path,
    )


def load_manifest(path: str | Path) -> ToolManifest:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml  # bundled with QGIS on all platforms
        except ImportError as exc:
            raise ManifestError("PyYAML is needed for .yaml manifests") from exc
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ManifestError(f"{path}: manifest must be a mapping")
    return parse_manifest(data, str(path))


def discover_manifests(folder: str | Path) -> tuple[list[ToolManifest], list[str]]:
    """All manifests below `folder`.

    Broken manifests are reported in the second list instead of raising,
    so one bad file does not hide a whole node pack.
    """
    found: list[ToolManifest] = []
    errors: list[str] = []
    for p in sorted(Path(folder).rglob("*")):
        if p.suffix.lower() in (".yaml", ".yml", ".json") and p.is_file():
            try:
                found.append(load_manifest(p))
            except (ManifestError, ValueError, OSError) as exc:
                errors.append(f"{p}: {exc}")
    return found, errors


class _Config(SimpleNamespace):
    def __getattr__(self, name: str) -> Any:  # only called when missing
        raise ManifestError(f"setting '{name}' is not set (QNodes > Settings > External tools)")


def resolve_executable(manifest: ToolManifest, config: dict[str, Any], platform: str | None = None) -> str:
    platform = platform or current_platform()
    template = manifest.executable.get(platform)
    if template is None:
        raise ManifestError(f"{manifest.label} is not available on {platform}")
    exe = template.format(config=_Config(**config))
    if os.sep not in exe and "/" not in exe:
        found = shutil.which(exe)
        if found is None:
            raise ManifestError(f"'{exe}' was not found on PATH")
        return found
    return exe


def build_command(
    manifest: ToolManifest, values: dict[str, Any], config: dict[str, Any], platform: str | None = None
) -> list[str]:
    """Argument list for the tool.

    The template is split into arguments *before* substitution, so a value
    with spaces (a path) always stays a single argument.
    """
    ns = {k: ("" if v is None else v) for k, v in values.items()}
    ns["config"] = _Config(**config)
    try:
        args = [tok.format(**ns) for tok in shlex.split(manifest.command)]
    except KeyError as exc:
        raise ManifestError(f"command uses unknown placeholder {exc}") from None
    args = [a for a in args if a != ""]  # empty optional values drop out
    return [resolve_executable(manifest, config, platform), *args]


def run_command(args: list[str], ctx: NodeContext, manifest: ToolManifest) -> str:
    """Run without a shell, stream output to the log, honour cancel."""
    env = {**os.environ, **manifest.env}
    progress = re.compile(manifest.progress_regex) if manifest.progress_regex else None
    ctx.log("$ " + " ".join(shlex.quote(a) for a in args))
    proc = subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, cwd=ctx.temp_dir
    )
    lines: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        lines.append(line)
        ctx.log(line.rstrip())
        if progress and ctx.feedback is not None:
            m = progress.search(line)
            if m:
                try:
                    ctx.feedback.setProgress(float(m.group(1)))
                except (ValueError, IndexError):
                    pass
        if ctx.is_canceled():
            proc.kill()
            proc.wait()
            raise ManifestError("canceled")
    code = proc.wait()
    output = "".join(lines)
    if code not in manifest.success_codes:
        tail = "".join(lines[-20:])
        raise ManifestError(f"{manifest.label} exited with code {code}\n{tail}")
    return output


def make_node_type(manifest: ToolManifest, io: IOAdapter | None = None) -> NodeType:
    io = io or IOAdapter()

    def compute(ctx: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for sdef in manifest.inputs:
            v = inputs.get(sdef.name)
            values[sdef.name] = io.to_file(v, sdef, ctx) if (v is not None and sdef.type in DATA_TYPES) else v
        out_paths: dict[str, str] = {}
        for sdef in manifest.outputs:
            if sdef.type in DATA_TYPES:
                ext = sdef.meta["format"][0]
                out_paths[sdef.name] = os.path.join(ctx.temp_dir, f"{ctx.node_id}_{sdef.name}.{ext}")
                values[sdef.name] = out_paths[sdef.name]
        stdout = run_command(build_command(manifest, values, ctx.config), ctx, manifest)
        results: dict[str, Any] = {}
        for sdef in manifest.outputs:
            if sdef.name in out_paths:
                p = out_paths[sdef.name]
                if not os.path.exists(p):
                    raise ManifestError(f"{manifest.label} did not write '{sdef.name}' ({p})")
                results[sdef.name] = io.from_file(p, sdef, ctx)
            elif sdef.type == SocketType.STRING:
                results[sdef.name] = stdout
        return results

    return NodeType(
        id=manifest.id,
        label=manifest.label,
        category=manifest.category,
        inputs=manifest.inputs,
        outputs=manifest.outputs,
        compute=compute,
        description=manifest.description,
        default_policy=manifest.policy,
        platforms=manifest.platforms,
        version=manifest.version,
    )
