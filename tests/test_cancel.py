"""Stopping a run: external tools end quickly (even when silent), with their child
processes, and leave no half-written results behind."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from qnodes.core import Engine, Graph, NodeRegistry, RunMode, SamplingSettings, Status
from qnodes.core.manifest import make_node_type, parse_manifest


class Feedback:
    def __init__(self) -> None:
        self.canceled = False
        self.lines: list[str] = []

    def isCanceled(self) -> bool:  # noqa: N802
        return self.canceled

    def cancel(self) -> None:
        self.canceled = True

    def setProgress(self, value: float) -> None:  # noqa: N802
        pass

    def pushInfo(self, text: str) -> None:  # noqa: N802
        self.lines.append(text)


def alive(pid: int) -> bool:
    if os.name == "nt":  # os.kill(pid, 0) would terminate the process on Windows
        raw = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True)
        out = raw.stdout.decode("ascii", "replace")
        return f'"{pid}"' in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


# A "tool" that starts a child process, writes part of its output, then works silently.
SLOW_TOOL = """\
import subprocess, sys, time
dst, pidfile = sys.argv[2], sys.argv[4]
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
open(pidfile, "w").write(str(child.pid))
open(dst, "w").write("half")
time.sleep(60)
"""


def _graph(tmp_path: Path):
    script = tmp_path / "slow.py"
    script.write_text(SLOW_TOOL)
    manifest = parse_manifest(
        {
            "id": "t.slow",
            "executable": sys.executable,
            "inputs": {"pidfile": {"type": "string"}},
            "outputs": {"dst": {"type": "file", "format": "txt"}},
            "command": f"{json.dumps(str(script))} -out {{dst}} -pid {{pidfile}}",
        }
    )
    reg = NodeRegistry()
    reg.register(make_node_type(manifest))
    g = Graph(reg)
    g.add_node("t.slow", id="slow", values={"pidfile": str(tmp_path / "child.pid")})
    return reg, g


def test_stop_ends_a_silent_tool_and_its_children(tmp_path):
    reg, g = _graph(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    pidfile = tmp_path / "child.pid"
    fb = Feedback()

    def stop_when_started() -> None:
        deadline = time.time() + 20
        while not pidfile.exists() and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)  # the tool is now sleeping without printing anything
        fb.cancel()

    threading.Thread(target=stop_when_started, daemon=True).start()
    start = time.perf_counter()
    r = Engine(reg, temp_dir=str(work)).evaluate(
        g, mode=RunMode.PREVIEW, sampling=SamplingSettings(), feedback=fb
    )
    elapsed = time.perf_counter() - start

    assert r["slow"].status == Status.CANCELED
    assert elapsed < 20, f"stopping took {elapsed:.1f}s"
    child = int(pidfile.read_text())
    for _ in range(50):  # the OS may need a moment to remove the process
        if not alive(child):
            break
        time.sleep(0.1)
    assert not alive(child), "the tool's child process survived Stop"
    assert not list(work.glob("slow_dst_*")), "a half-written output was left behind"


def test_each_run_writes_a_new_output_file(tmp_path):
    """A later run (stopped or not) must never overwrite the file of a cached result."""
    script = tmp_path / "tool.py"
    script.write_text("import sys\nopen(sys.argv[2], 'w').write(sys.argv[4])\n")
    manifest = parse_manifest(
        {
            "id": "t.write",
            "executable": sys.executable,
            "inputs": {"text": {"type": "string"}},
            "outputs": {"dst": {"type": "file", "format": "txt"}},
            "command": f"{json.dumps(str(script))} -out {{dst}} -text {{text}}",
        }
    )
    reg = NodeRegistry()
    reg.register(make_node_type(manifest))
    g = Graph(reg)
    g.add_node("t.write", id="w", values={"text": "one"})
    engine = Engine(reg, temp_dir=str(tmp_path))
    first = engine.evaluate(g, mode=RunMode.PREVIEW, sampling=SamplingSettings())["w"]
    g.set_value("w", "text", "two")
    second = engine.evaluate(g, mode=RunMode.PREVIEW, sampling=SamplingSettings())["w"]
    assert first.outputs["dst"] != second.outputs["dst"]
    assert Path(first.outputs["dst"]).read_text() == "one"
    assert Path(second.outputs["dst"]).read_text() == "two"
