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


# ---- node packs with many tools (WhiteboxTools) ------------------------------------------


def test_pack_file_defaults_and_bad_tools(tmp_path):
    from qnodes.core.manifest import load_manifests

    pack = {
        "format": "qnodes-pack",
        "defaults": {"executable": "{config.tool}", "progress_regex": "(\\d+)%"},
        "tools": [
            {"id": "p.a", "command": "--run=A", "outputs": {"o": {"type": "string"}}},
            {"id": "p.b", "command": "--run=B", "executable": "other"},
            {"id": "p.bad", "command": "x", "outputs": {"o": {"type": "raster"}}},  # no format
        ],
    }
    (tmp_path / "pack.json").write_text(json.dumps(pack))
    found, errors = load_manifests(tmp_path / "pack.json")
    assert [m.id for m in found] == ["p.a", "p.b"]
    assert found[0].executable["linux"] == "{config.tool}" and found[0].progress_regex == "(\\d+)%"
    assert found[1].executable["windows"] == "other"  # a tool's own value wins
    assert len(errors) == 1 and "p.bad" in errors[0] and "needs a 'format'" in errors[0]
    manifests, errors = discover_manifests(tmp_path)
    assert len(manifests) == 2 and len(errors) == 1


def test_switches_lists_and_unset_options():
    m = parse_manifest(
        {
            **BASE,
            "inputs": {
                "dem": {"type": "raster", "format": ["tif"], "multi": True, "separator": ";"},
                "fix": {"type": "bool", "flag": "--fix_flats", "default": True},
                "inc": {"type": "number", "optional": True},
                "verbose": {"type": "bool"},
            },
            "outputs": {"dst": {"type": "raster", "format": "tif"}},
            "command": "--dem={dem} {fix} --inc={inc} --verbose={verbose} -o={dst}",
            "executable": sys.executable,
        }
    )
    args = build_command(
        m, {"dem": "a.tif;b.tif", "fix": True, "inc": None, "verbose": False, "dst": "o.tif"}, {}
    )
    assert args[1:] == ["--dem=a.tif;b.tif", "--fix_flats", "--verbose=false", "-o=o.tif"]
    args = build_command(m, {"dem": "a.tif", "fix": False, "inc": 0.5, "verbose": True, "dst": "o.tif"}, {})
    assert args[1:] == ["--dem=a.tif", "--inc=0.5", "--verbose=true", "-o=o.tif"]
    with pytest.raises(ManifestError, match="only for bool"):
        parse_manifest({**BASE, "inputs": {"k": {"type": "integer", "flag": "--k"}}})
    with pytest.raises(ManifestError, match="copy_of names no input"):
        parse_manifest({**BASE, "outputs": {"r": {"type": "vector", "copy_of": "nope"}}})


def test_copy_of_never_changes_the_input(tmp_path):
    """A tool that edits its input file in place gets a copy; the copy is the output."""
    script = tmp_path / "edit.py"
    script.write_text(
        "import sys, os\n"
        "path = sys.argv[1].split('=', 1)[1]\n"
        "values = sys.argv[2].split('=', 1)[1].split(';')\n"
        "open(path, 'a').write(' edited ' + ' '.join(values))\n"
        "base = os.path.splitext(path)[0]\n"
        "open(base + '.dbf', 'a').write(' dbf too')\n"
    )
    data = tmp_path / "data"
    data.mkdir()
    (data / "roads.shp").write_text("shape")
    (data / "roads.dbf").write_text("table")
    m = parse_manifest(
        {
            "id": "t.edit",
            "executable": sys.executable,
            "inputs": {
                "input": {"type": "vector", "format": ["shp"]},
                "values": {"type": "raster", "format": ["tif"], "multi": True, "accepts": ["number"]},
            },
            "outputs": {"result": {"type": "vector", "copy_of": "input"}},
            "command": f"{json.dumps(str(script))} --input={{input}} --values={{values}}",
        }
    )
    reg = NodeRegistry()
    reg.register(make_node_type(m))
    g = Graph(reg)
    g.add_node("t.edit", id="e", values={"input": str(data / "roads.shp"), "values": [2.5, "b.tif"]})
    work = tmp_path / "work"
    work.mkdir()
    r = Engine(reg, temp_dir=str(work)).evaluate(g, mode=RunMode.FULL, sampling=SamplingSettings())
    assert r["e"].status == Status.OK, r["e"].error
    out = Path(r["e"].outputs["result"])
    assert out.parent == work and out.read_text() == "shape edited 2.5 b.tif"
    assert out.with_suffix(".dbf").read_text() == "table dbf too"  # the shapefile's other files came along
    assert (data / "roads.shp").read_text() == "shape" and (data / "roads.dbf").read_text() == "table"


def test_whitebox_pack():
    manifests, errors = discover_manifests(ROOT / "nodepacks" / "whitebox")
    assert errors == []
    ids = {m.id for m in manifests}
    assert len(manifests) > 400 and len(ids) == len(manifests)
    assert {"whitebox.fill_depressions", "whitebox.d8_flow_accumulation", "whitebox.polygon_area"} <= ids
    for m in manifests:
        assert m.id.startswith("whitebox.") and m.category.startswith("WhiteboxTools / ")
        assert m.executable == {p: "{config.whitebox_tools}" for p in ("windows", "linux", "macos")}
        assert m.outputs, m.id
        for i in m.inputs:  # lidar tools never run in batch mode on a whole folder
            if i.type.value == "pointcloud":
                assert not i.optional, m.id
    fill = next(m for m in manifests if m.id == "whitebox.fill_depressions")
    args = build_command(
        fill, {"dem": "a.tif", "output": "b.tif", "fix_flats": True}, {"whitebox_tools": sys.executable}
    )
    assert args[1:] == ["--run=FillDepressions", "-v", "--dem=a.tif", "--output=b.tif", "--fix_flats"]
    area = next(m for m in manifests if m.id == "whitebox.polygon_area")
    assert area.outputs[0].meta["copy_of"] == "input"


def test_setting_may_be_the_unzipped_folder(tmp_path):
    """A setting with `find:` takes the folder of a download: the program is found inside it."""
    from qnodes.core.manifest import resolve_executable, tool_status

    m = parse_manifest(
        {
            **BASE,
            "executable": "{config.wbt}",
            "settings": {
                "wbt": {"label": "WhiteboxTools folder", "type": "folder", "find": "whitebox_tools"}
            },
        }
    )
    unzipped = tmp_path / "WhiteboxTools_win_amd64"
    (unzipped / "WBT" / "img").mkdir(parents=True)
    exe = unzipped / "WBT" / ("whitebox_tools.exe" if sys.platform.startswith("win") else "whitebox_tools")
    exe.write_text("")
    for chosen in (
        tmp_path,
        unzipped,
        unzipped / "WBT",
        exe,
    ):  # the download folder, unzipped, WBT, the program
        assert resolve_executable(m, {"wbt": str(chosen)}) == str(exe), chosen
        assert tool_status(m, {"wbt": str(chosen)}) == (True, str(exe))
    ok, msg = tool_status(m, {"wbt": str(tmp_path / "WhiteboxTools_win_amd64.zip")})
    assert not ok and "unzip it" in msg
    empty = tmp_path / "empty"
    empty.mkdir()
    ok, msg = tool_status(m, {"wbt": str(empty)})
    assert not ok and "no whitebox_tools program in" in msg
    deep = tmp_path / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    (deep / exe.name).write_text("")
    assert not tool_status(m, {"wbt": str(tmp_path / "a")})[0]  # only three folders deep
    source = tmp_path / "whitebox-tools-2.4.0" / "whitebox-tools-2.4.0"  # GitHub's "Source code" zip
    source.mkdir(parents=True)
    (source / "Cargo.toml").write_text("")
    m.settings["wbt"]["download"] = "https://example.org/get"
    ok, msg = tool_status(m, {"wbt": str(source.parent)})
    assert (
        not ok and "this is source code" in msg and msg.endswith("Download it from https://example.org/get")
    )


def test_whitebox_pack_setting_is_a_folder():
    manifests, _ = discover_manifests(ROOT / "nodepacks" / "whitebox")
    spec = manifests[0].settings["whitebox_tools"]
    assert spec["type"] == "folder" and spec["find"] == "whitebox_tools"


def test_retry_codes_run_a_crashing_tool_once_more(tmp_path):
    """WhiteboxTools sometimes panics (exit code 101) and runs fine the next time."""
    from qnodes.core.manifest import run_command
    from qnodes.core.registry import NodeContext

    script = tmp_path / "flaky.py"
    script.write_text(
        "import os, sys\n"
        "mark = sys.argv[1]\n"
        "if not os.path.exists(mark):\n"
        "    open(mark, 'w').close()\n"
        "    print('panicked'); sys.exit(101)\n"
        "print('fine')\n"
    )
    logged = []
    ctx = NodeContext(sampling=None, is_preview=False, temp_dir=str(tmp_path), node_id="t")
    ctx.log = logged.append
    flaky = parse_manifest({**BASE, "retry_codes": [101]})
    assert flaky.retry_codes == (101,)
    out = run_command([sys.executable, str(script), str(tmp_path / "a")], ctx, flaky)
    assert "fine" in out and any("once more" in line for line in logged), logged
    # without retry_codes the first crash is the error
    with pytest.raises(ManifestError, match="exited with code 101"):
        run_command([sys.executable, str(script), str(tmp_path / "b")], ctx, parse_manifest(BASE))
    # a tool that keeps crashing is retried only once
    script.write_text("import sys\nsys.exit(101)\n")
    with pytest.raises(ManifestError, match="exited with code 101"):
        run_command([sys.executable, str(script)], ctx, flaky)
