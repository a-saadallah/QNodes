import json
import sys
from pathlib import Path

import pytest

from qnodes.core import Engine, Graph, NodeRegistry, RunMode, SamplingSettings, Status
from qnodes.core.manifest import (
    ManifestError,
    build_command,
    discover_manifests,
    make_node_type,
    parse_manifest,
)

ROOT = Path(__file__).resolve().parents[1]

BASE = {
    "id": "t.tool",
    "executable": {"windows": "{config.tool}", "linux": "{config.tool}", "macos": "{config.tool}"},
    "inputs": {"src": {"type": "file"}, "k": {"type": "integer", "default": 6}},
    "outputs": {"dst": {"type": "file", "format": "txt"}},
    "command": "-in {src} -k {k} -out {dst}",
}


def test_paths_with_spaces_stay_one_argument():
    m = parse_manifest(BASE)
    args = build_command(
        m,
        {"src": "/data/my file.las", "k": 3, "dst": "/tmp/o.txt"},
        {"tool": "/opt/My Tool/bin/tool"},
        platform="linux",
    )
    assert args == ["/opt/My Tool/bin/tool", "-in", "/data/my file.las", "-k", "3", "-out", "/tmp/o.txt"]


def test_missing_setting_has_clear_message():
    m = parse_manifest(BASE)
    with pytest.raises(ManifestError, match="setting 'tool' is not set"):
        build_command(m, {"src": "a", "k": 1, "dst": "b"}, {}, platform="linux")


def test_platform_restriction():
    m = parse_manifest({**BASE, "executable": {"windows": "C:/x/tool.exe"}})
    assert m.platforms == ("windows",)
    with pytest.raises(ManifestError, match="not available on linux"):
        build_command(m, {"src": "a", "k": 1, "dst": "b"}, {}, platform="linux")


def test_invalid_manifests():
    with pytest.raises(ManifestError):
        parse_manifest({k: v for k, v in BASE.items() if k != "command"})
    with pytest.raises(ManifestError):
        parse_manifest({**BASE, "executable": {"amiga": "x"}})
    with pytest.raises(ManifestError):
        parse_manifest({**BASE, "outputs": {"dst": {"type": "raster"}}})  # no format


def test_example_packs_load():
    manifests, errors = discover_manifests(ROOT / "nodepacks")
    assert errors == []
    assert {m.id for m in manifests} >= {"cloudcompare.sor_filter", "snap.calibrate"}


def test_runs_external_process(tmp_path):
    """End to end: a tiny Python script acts as the external tool."""
    script = tmp_path / "tool.py"
    script.write_text(
        "import sys\n"
        "src, k, dst = sys.argv[2], int(sys.argv[4]), sys.argv[6]\n"
        "data = open(src).read()\n"
        "print('progress 50%')\n"
        "open(dst, 'w').write(data.upper() * k)\n"
    )
    inp = tmp_path / "in.txt"
    inp.write_text("ab")
    manifest = parse_manifest(
        {
            **BASE,
            "command": f"{json.dumps(str(script))} " + BASE["command"],
            "executable": sys.executable,
            "progress_regex": r"(\d+)%",
        }
    )
    reg = NodeRegistry()
    reg.register(make_node_type(manifest))
    g = Graph(reg)
    g.add_node("t.tool", id="tool", values={"src": str(inp), "k": 2})
    r = Engine(reg, temp_dir=str(tmp_path)).evaluate(g, mode=RunMode.PREVIEW, sampling=SamplingSettings())
    assert r["tool"].status == Status.OK, r["tool"].error
    assert Path(r["tool"].outputs["dst"]).read_text() == "ABAB"


# ---- settings ({config.NAME}) -----------------------------------------------------------


def test_settings_found_in_manifests():
    from qnodes.core.manifest import collect_settings, config_keys

    tool = parse_manifest(BASE)
    snap = parse_manifest(
        {**BASE, "id": "t.snap", "label": "Snap tool", "executable": "{config.snap_home}/bin/gpt"}
    )
    assert config_keys(tool) == {"tool"} and config_keys(snap) == {"snap_home"}
    settings = {s.name: s for s in collect_settings([tool, snap], saved={"mine": "/x"})}
    assert settings["tool"].kind == "file" and settings["tool"].used_by == [tool]
    assert settings["snap_home"].kind == "folder"  # followed by a path separator
    assert settings["snap_home"].label == "Snap home"
    assert settings["mine"].used_by == []  # saved, but no installed tool uses it


def test_declared_settings_win():
    from qnodes.core.manifest import collect_settings

    m = parse_manifest(
        {
            **BASE,
            "settings": {"tool": {"label": "My program", "type": "folder", "description": "Where it lives"}},
        }
    )
    (s,) = collect_settings([m])
    assert (s.label, s.kind, s.description) == ("My program", "folder", "Where it lives")
    with pytest.raises(ManifestError, match="file' or 'folder"):
        parse_manifest({**BASE, "settings": {"tool": {"type": "drive"}}})


def test_tool_status(tmp_path):
    from qnodes.core.manifest import tool_status

    m = parse_manifest({**BASE, "executable": "{config.home}/bin/tool"})
    assert tool_status(m, {}) == (False, "setting 'home' is not set: QNodes toolbar › Settings")
    assert tool_status(m, {"home": ""})[0] is False  # empty counts as not set
    ok, msg = tool_status(m, {"home": str(tmp_path)})
    assert not ok and msg.startswith("not found")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "tool").write_text("")
    assert tool_status(m, {"home": str(tmp_path)})[0] is True


def test_bundled_packs_declare_their_settings():
    from qnodes.core.manifest import collect_settings

    manifests, _ = discover_manifests(ROOT / "nodepacks")
    settings = {s.name: s for s in collect_settings(manifests)}
    assert (
        settings["snap_home"].kind == "folder" and settings["snap_home"].label == "SNAP installation folder"
    )
    assert settings["cloudcompare_path"].kind == "file"
