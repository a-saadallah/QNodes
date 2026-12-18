"""Download and set up: which zip for this computer, unpacking safely, replacing old copies."""

import zipfile

import pytest

from qnodes.core import toolinstall
from qnodes.core.manifest import ManifestError, collect_settings, parse_manifest

SPEC = {
    "windows": "https://x.org/win.zip",
    "linux": "https://x.org/linux.zip",
    "macos": "https://x.org/mac_intel.zip",
    "macos-arm64": "https://x.org/mac_m.zip",
}


def make_zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return path


def test_url_for_this_computer():
    assert toolinstall.install_url(SPEC, "windows", "x86_64") == "https://x.org/win.zip"
    assert toolinstall.install_url(SPEC, "macos", "arm64") == "https://x.org/mac_m.zip"
    assert toolinstall.install_url(SPEC, "macos", "x86_64") == "https://x.org/mac_intel.zip"
    assert toolinstall.install_url(SPEC, "linux", "arm64") == "https://x.org/linux.zip"
    assert toolinstall.install_url({"linux": "https://x.org/l.zip"}, "windows", "x86_64") is None
    assert toolinstall.install_url(None) is None


def test_install_spec_in_manifests():
    base = {"id": "t", "command": "x", "executable": "{config.tool}"}
    m = parse_manifest(
        {**base, "settings": {"tool": {"find": "tool", "install": SPEC, "install_size": "3 MB"}}}
    )
    (s,) = collect_settings([m])
    assert s.install == SPEC and s.install_size == "3 MB" and s.find == "tool"
    for bad in ({"windows": "http://x.org/a.zip"}, {"amiga": "https://x.org/a.zip"}, "https://x.org/a.zip"):
        with pytest.raises(ManifestError, match="setting 'tool'"):
            parse_manifest({**base, "settings": {"tool": {"install": bad}}})
    file_url = {"windows": "file:///Z:/team/tools/tool.zip"}  # a zip on a team share
    assert parse_manifest({**base, "settings": {"tool": {"install": file_url}}}).settings["tool"]["install"]


def test_unpack_replaces_the_old_copy(tmp_path):
    target = tmp_path / "tools" / "wbt"
    z1 = make_zip(tmp_path / "v1.zip", {"Tool_win/WBT/whitebox_tools.exe": "v1", "Tool_win/WBT/old.txt": "x"})
    program = toolinstall.unpack(z1, target, ["whitebox_tools"])
    assert program == str(target / "Tool_win" / "WBT" / "whitebox_tools.exe")
    z2 = make_zip(tmp_path / "v2.zip", {"Tool_win/WBT/whitebox_tools.exe": "v2"})
    toolinstall.unpack(z2, target, ["whitebox_tools"])
    assert (target / "Tool_win" / "WBT" / "whitebox_tools.exe").read_text() == "v2"
    assert not (target / "Tool_win" / "WBT" / "old.txt").exists()
    assert sorted(p.name for p in target.parent.iterdir()) == ["wbt"]  # no work folders left


def test_bad_downloads_keep_the_working_copy(tmp_path):
    target = tmp_path / "wbt"
    toolinstall.unpack(
        make_zip(tmp_path / "ok.zip", {"WBT/whitebox_tools": "ok"}), target, ["whitebox_tools"]
    )
    no_program = make_zip(tmp_path / "src.zip", {"src/Cargo.toml": ""})
    with pytest.raises(toolinstall.InstallError, match="no whitebox_tools program"):
        toolinstall.unpack(no_program, target, ["whitebox_tools"])
    (tmp_path / "page.zip").write_text("<html>not found</html>")  # a web page instead of the zip
    with pytest.raises(toolinstall.InstallError, match="not a zip file"):
        toolinstall.unpack(tmp_path / "page.zip", target, ["whitebox_tools"])
    evil = make_zip(tmp_path / "evil.zip", {"../../outside.txt": "x", "WBT/whitebox_tools": "x"})
    with pytest.raises(toolinstall.InstallError, match="outside its folder"):
        toolinstall.unpack(evil, target, ["whitebox_tools"])
    assert not (tmp_path / "outside.txt").exists()
    assert (target / "WBT" / "whitebox_tools").read_text() == "ok"
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_dir()) == ["wbt"]
