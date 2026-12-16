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
import uuid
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
    settings: dict[str, dict[str, str]] = field(default_factory=dict)  # optional labels for {config.*}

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
        settings=_parse_settings(data.get("settings")),
    )


def _parse_settings(raw: Any) -> dict[str, dict[str, str]]:
    """Optional `settings:` block: {name: {label, type: file|folder, description}}."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ManifestError("'settings' must be a mapping")
    out: dict[str, dict[str, str]] = {}
    for name, spec in raw.items():
        spec = spec if isinstance(spec, dict) else {"label": str(spec)}
        kind = spec.get("type", "")
        if kind and kind not in ("file", "folder"):
            raise ManifestError(f"setting '{name}': type must be 'file' or 'folder'")
        out[str(name)] = {k: str(v) for k, v in spec.items() if k in ("label", "type", "description")}
    return out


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


# ---- settings ({config.NAME}) ------------------------------------------------------

_CONFIG_RE = re.compile(r"\{config\.(\w+)\}([/\\])?")


@dataclass
class ToolSetting:
    """A local setting that tools read through `{config.NAME}` (a program or folder path)."""

    name: str
    label: str
    kind: str  # "file" or "folder"
    description: str = ""
    used_by: list[ToolManifest] = field(default_factory=list)


def _templates(manifest: ToolManifest) -> list[str]:
    return [*manifest.executable.values(), manifest.command, *manifest.env.values()]


def config_keys(manifest: ToolManifest) -> set[str]:
    return {m.group(1) for t in _templates(manifest) for m in _CONFIG_RE.finditer(t)}


def collect_settings(manifests: list[ToolManifest], saved: dict[str, Any] | None = None) -> list[ToolSetting]:
    """Every setting the tools use (plus `saved` ones no tool uses), sorted by label.

    Labels and types come from the manifests' `settings:` blocks; without one, a
    placeholder followed by a path separator (`{config.snap_home}/bin/gpt`) is a
    folder, anything else a program file."""
    found: dict[str, ToolSetting] = {}
    for m in manifests:
        for t in _templates(m):
            for match in _CONFIG_RE.finditer(t):
                name = match.group(1)
                s = found.get(name)
                if s is None:
                    s = found[name] = ToolSetting(name, name.replace("_", " ").capitalize(), "file")
                if match.group(2):
                    s.kind = "folder"
                if m not in s.used_by:
                    s.used_by.append(m)
    for m in manifests:  # declared labels and types win over guesses
        for name, spec in m.settings.items():
            s = found.setdefault(name, ToolSetting(name, name.replace("_", " ").capitalize(), "file"))
            s.label = spec.get("label") or s.label
            s.kind = spec.get("type") or s.kind
            s.description = spec.get("description") or s.description
    for name in saved or {}:
        found.setdefault(name, ToolSetting(name, name.replace("_", " ").capitalize(), "file"))
    return sorted(found.values(), key=lambda s: s.label.lower())


def tool_status(
    manifest: ToolManifest, config: dict[str, Any], platform: str | None = None
) -> tuple[bool, str]:
    """(ok, message): can this tool be started with these settings on this computer?"""
    config = {k: v for k, v in config.items() if v not in (None, "")}  # empty = not set
    try:
        exe = resolve_executable(manifest, config, platform)
    except ManifestError as exc:
        return False, str(exc)
    if not os.path.isfile(exe):
        return False, f"not found: {exe}"
    return True, exe


class _Config(SimpleNamespace):
    def __getattr__(self, name: str) -> Any:  # only called when missing
        raise ManifestError(f"setting '{name}' is not set: QNodes toolbar › Settings")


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


class Canceled(ManifestError):
    """The run was stopped while the tool was running."""


_POLL = 0.1  # seconds between checks for Stop while a tool runs (also when it prints nothing)
_GRACE = 3.0  # seconds a tool gets to exit after a polite stop before it is killed


def _popen_options() -> dict[str, Any]:
    """Start tools in their own process group so Stop reaches their child processes
    too (SNAP's gpt starts Java, wrappers start the real program), and never let
    them wait for keyboard input or open a console window."""
    opts: dict[str, Any] = {"stdin": subprocess.DEVNULL}
    if os.name == "nt":
        opts["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "CREATE_NO_WINDOW", 0
        )
    else:
        opts["start_new_session"] = True
    return opts


def kill_process_tree(proc: subprocess.Popen, grace: float = _GRACE) -> None:
    """Stop a tool and everything it started. Safe to call when it already exited."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        # taskkill /T also ends the children; Popen.kill() would only end the top process.
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        import signal

        try:
            os.killpg(proc.pid, signal.SIGTERM)  # polite first: tools may clean up
            proc.wait(grace)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        pass


def run_command(args: list[str], ctx: NodeContext, manifest: ToolManifest) -> str:
    """Run without a shell and stream output to the log.

    Stop is checked every 0.1 s, also while the tool prints nothing, and ends the
    tool together with every process it started.
    """
    import queue
    import threading

    env = {**os.environ, **manifest.env}
    progress = re.compile(manifest.progress_regex) if manifest.progress_regex else None
    ctx.log("$ " + " ".join(shlex.quote(a) for a in args))
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        env=env,
        cwd=ctx.temp_dir,
        **_popen_options(),
    )
    assert proc.stdout is not None
    stream = proc.stdout
    lines_in: queue.Queue = queue.Queue()

    def read() -> None:
        try:
            for line in stream:
                lines_in.put(line)
        except (OSError, ValueError):
            pass
        finally:
            lines_in.put(None)  # end of output

    reader = threading.Thread(target=read, name="qnodes-tool-output", daemon=True)
    reader.start()
    lines: list[str] = []
    try:
        while True:
            if ctx.is_canceled():
                ctx.log(f"Stopping {manifest.label}…")
                kill_process_tree(proc)
                raise Canceled("canceled")
            try:
                line = lines_in.get(timeout=_POLL)
            except queue.Empty:
                continue
            if line is None:
                break
            lines.append(line)
            ctx.log(line.rstrip())
            if progress and ctx.feedback is not None:
                m = progress.search(line)
                if m:
                    try:
                        ctx.feedback.setProgress(float(m.group(1)))
                    except (ValueError, IndexError):
                        pass
        code = proc.wait()
    finally:
        if proc.poll() is None:  # an error in this function: never leave the tool running
            kill_process_tree(proc)
        reader.join(1.0)
        stream.close()
    output = "".join(lines)
    if code not in manifest.success_codes:
        tail = "".join(lines[-20:])
        raise ManifestError(f"{manifest.label} exited with code {code}\n{tail}")
    return output


def _remove_files(paths) -> None:
    for p in paths:
        try:
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            elif os.path.exists(p):
                os.remove(p)
        except OSError:
            pass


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
                # A fresh name per run: an earlier (cached) result keeps its file intact.
                tag = uuid.uuid4().hex[:8]
                out_paths[sdef.name] = os.path.join(ctx.temp_dir, f"{ctx.node_id}_{sdef.name}_{tag}.{ext}")
                values[sdef.name] = out_paths[sdef.name]
        try:
            stdout = run_command(build_command(manifest, values, ctx.config), ctx, manifest)
        except BaseException:
            _remove_files(out_paths.values())  # half-written results must never be picked up
            raise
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
