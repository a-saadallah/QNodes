"""Settings › Download and set up: the zip a node pack names is downloaded (QGIS network access),
unpacked into the tools folder and set as the tool's folder. Uses a file:// zip (no internet).
QNODES_REAL_DOWNLOAD=1 also downloads the real WhiteboxTools from whiteboxgeo.com.
Settings are never saved (the dialog is closed with Cancel); the tools folder is temporary."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "qnodes", os.path.join(_ROOT, "__init__.py"), submodule_search_locations=[_ROOT]
)
sys.modules["qnodes"] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sys.modules["qnodes"])
from qgis.core import QgsApplication

app = QgsApplication([], True)
app.initQgis()

from qgis.PyQt.QtCore import QUrl

from qnodes.core.manifest import parse_manifest, tool_status
from qnodes.qgis_nodes.tool_settings import tool_config
from qnodes.ui.settings_dialog import SettingsDialog

TMP = Path(tempfile.mkdtemp(prefix="qnodes_install_"))
PROGRAM = "fake_tool.exe" if sys.platform.startswith("win") else "fake_tool"
zip_path = TMP / "FakeTool_win_amd64.zip"
with zipfile.ZipFile(zip_path, "w") as z:
    z.writestr(f"FakeTool_win_amd64/BIN/{PROGRAM}", "x" * 200_000)
    z.writestr("FakeTool_win_amd64/readme.txt", "hello")
url = QUrl.fromLocalFile(str(zip_path)).toString()
system_urls = {s: url for s in ("windows", "linux", "macos")}


def manifest(urls):
    return parse_manifest(
        {
            "id": "t.fake",
            "label": "Fake tool",
            "command": "--x",
            "executable": "{config.fake_tool}",
            "settings": {
                "fake_tool": {
                    "label": "Fake tool folder",
                    "type": "folder",
                    "find": "fake_tool",
                    "install": urls,
                    "install_size": "0.2 MB",
                }
            },
        }
    )


class Reg:
    def __init__(self, m):
        self.manifests = {m.id: m}


saved_before = tool_config()
asked, errors = [], []
install_dir = TMP / "tools"
dlg = SettingsDialog(Reg(manifest(system_urls)), None, None, str(install_dir))
dlg.confirm_install = lambda setting, u, target: asked.append((u, target)) or True
dlg.show_install_error = errors.append
row = dlg.rows["fake_tool"]
assert row.install_btn is not None and url in row.install_btn.toolTip()

folder = dlg.install("fake_tool")
assert not errors, errors
assert asked == [(url, str(install_dir / "fake_tool"))], asked
assert folder == str(install_dir / "fake_tool") and row.value == folder
assert (install_dir / "fake_tool" / "FakeTool_win_amd64" / "BIN" / PROGRAM).is_file()
assert dlg.check("fake_tool")[0] is True, dlg.check("fake_tool")
assert not any(p.name.endswith(".zip") for p in install_dir.iterdir())  # the download is cleaned up
print("installed:", folder)

# declined: nothing happens
dlg.confirm_install = lambda *a: False
row.widget.setFilePath("")
assert dlg.install("fake_tool") is None and row.value == ""
# a broken link: an error, the working copy stays
dlg.confirm_install = lambda *a: True
broken = SettingsDialog(
    Reg(manifest({s: url.replace(".zip", "_missing.zip") for s in system_urls})), None, None, str(install_dir)
)
broken.confirm_install = lambda *a: True
broken.show_install_error = errors.append
assert broken.install("fake_tool") is None
assert errors and "download failed" in errors[0].lower(), errors
assert (install_dir / "fake_tool" / "FakeTool_win_amd64" / "BIN" / PROGRAM).is_file()
broken.reject()
dlg.reject()  # Cancel: nothing saved
assert tool_config() == saved_before

if os.environ.get("QNODES_REAL_DOWNLOAD") == "1":
    from qnodes.core.manifest import discover_manifests

    packs, _ = discover_manifests(Path(_ROOT) / "nodepacks" / "whitebox")
    real = SettingsDialog(Reg(packs[0]), None, None, str(TMP / "real_tools"))
    real.confirm_install = lambda *a: True
    real.show_install_error = lambda text: (_ for _ in ()).throw(AssertionError(text))
    folder = real.install("whitebox_tools")
    ok, exe = tool_status(packs[0], {"whitebox_tools": folder})
    assert ok, exe
    out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=60).stdout
    assert "WhiteboxTools" in out, out
    print("real WhiteboxTools:", out.splitlines()[0], "at", exe)
    real.reject()
    assert tool_config() == saved_before

app.exitQgis()
print("OK")
