"""QNodes settings: where the external tools used by node packs are installed, and the
node group library folders."""

from __future__ import annotations

import os
import re

from qgis.gui import QgsFileWidget
from qgis.PyQt.QtCore import Qt, QUrl
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..core.manifest import ToolSetting, collect_settings, tool_status
from ..core.registry import current_platform
from ..qgis_nodes.tool_settings import save_tool_config, tool_config
from .help import open_help

OK_COLOR, BAD_COLOR, DIM_COLOR = "#3f9f3f", "#d04040", "#8a8a8a"


def _mode(name: str):
    """QgsFileWidget storage mode, on QGIS 3 (unscoped enums) and QGIS 4 (scoped)."""
    return getattr(getattr(QgsFileWidget, "StorageMode", QgsFileWidget), name)


def used_by_text(tools, plain: bool = False, shown: int = 4) -> str:
    """'A, B, C' or 'A, B, C, D and 469 more' (a node pack can have hundreds of tools)."""
    labels = list(tools) if plain else [m.label for m in tools]
    if not labels:
        return "not used by any installed tool"
    if len(labels) <= shown + 1:
        return ", ".join(labels)
    return ", ".join(labels[:shown]) + f" and {len(labels) - shown} more"


class _Row:
    def __init__(self, setting: ToolSetting, value: str) -> None:
        self.setting = setting
        self.widget = QgsFileWidget()
        self.widget.setStorageMode(_mode("GetDirectory" if setting.kind == "folder" else "GetFile"))
        if setting.kind == "file" and current_platform() == "windows":
            self.widget.setFilter("Programs (*.exe *.bat *.cmd);;All files (*)")
        self.widget.setDialogTitle(setting.label)
        self.widget.setFilePath(value)
        self.status = QLabel()
        self.status.setMinimumWidth(110)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

    @property
    def value(self) -> str:
        return self.widget.filePath().strip()


class SettingsDialog(QDialog):
    def __init__(self, registry, parent=None, user_packs_dir: str | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("QNodes Settings")
        from .graphbar import plugin_icon

        self.setWindowIcon(plugin_icon())
        self.resize(780, 680)
        self.manifests = list(getattr(registry, "manifests", {}).values())
        self.user_packs_dir = user_packs_dir
        self.rows: dict[str, _Row] = {}

        layout = QVBoxLayout(self)
        title = QLabel("<b style='font-size:13pt'>External tools</b>")
        intro = QLabel(
            "Where the programs used by node packs are installed (WhiteboxTools, SNAP, CloudCompare, …). "
            "These paths stay on this computer: they are never saved in graphs or projects. "
            "A tool that is not set shows a red badge with “not set” when it runs."
        )
        intro.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(intro)

        self.grid_host = QWidget()
        host_layout = QVBoxLayout(self.grid_host)
        host_layout.setContentsMargins(0, 8, 0, 0)
        self.grid = QGridLayout()
        host_layout.addLayout(self.grid)
        host_layout.addStretch(1)  # rows stay at the top
        self.grid.setColumnStretch(1, 1)
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(4)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.grid_host)
        scroll.setMinimumHeight(230)  # about three tools visible without scrolling
        layout.addWidget(scroll, 1)

        saved = tool_config()
        self._settings = collect_settings(self.manifests, saved)
        for s in self._settings:
            self._add_row(s, saved.get(s.name, ""))
        self.empty = QLabel(
            "No installed node pack needs a program path. Add node packs to get external tools."
        )
        self.empty.setStyleSheet(f"color: {DIM_COLOR};")
        self.empty.setVisible(not self.rows)
        layout.addWidget(self.empty)

        tools = QHBoxLayout()
        add = QPushButton("Add setting…")
        add.setToolTip("For your own node packs: a name used as {config.NAME} in a manifest")
        add.clicked.connect(self._add_custom)
        folder = QPushButton("Open node-pack folder")
        folder.setToolTip(user_packs_dir or "")
        folder.setEnabled(bool(user_packs_dir))
        folder.clicked.connect(self._open_packs_folder)
        tools.addWidget(add)
        tools.addWidget(folder)
        tools.addStretch(1)
        layout.addLayout(tools)

        # ---- node group library ----
        from ..qgis_nodes import group_library

        lib_title = QLabel("<b style='font-size:13pt'>Node group library</b>")
        lib_intro = QLabel(
            "Groups you save with right-click › <i>Save to library…</i> are offered in the add-node search "
            "(<i>Node groups › Library</i>) in every project. A team folder, e.g. on a shared drive, "
            "makes your colleagues' groups available too."
        )
        lib_intro.setWordWrap(True)
        layout.addWidget(lib_title)
        layout.addWidget(lib_intro)
        lib_grid = QGridLayout()
        lib_grid.setColumnStretch(1, 1)
        self.my_library = str(group_library.user_library_dir())
        mine = QLabel(self.my_library)
        mine.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        open_mine = QPushButton("Open folder")
        open_mine.clicked.connect(lambda: self._open_folder(self.my_library))
        lib_grid.addWidget(QLabel("<b>My library</b>"), 0, 0)
        lib_grid.addWidget(mine, 0, 1)
        lib_grid.addWidget(open_mine, 0, 2)
        self.team_library = QgsFileWidget()
        self.team_library.setStorageMode(_mode("GetDirectory"))
        self.team_library.setDialogTitle("Team library folder")
        self.team_library.setFilePath(group_library.team_library_dir())
        lib_grid.addWidget(QLabel("<b>Team library</b>"), 1, 0)
        lib_grid.addWidget(self.team_library, 1, 1, 1, 2)
        layout.addLayout(lib_grid)

        # ---- editor ----
        from qgis.core import QgsSettings

        from .scene import MAKE_ROOM_KEY, GraphScene

        layout.addWidget(QLabel("<b style='font-size:13pt'>Editor</b>"))
        self.make_room = QCheckBox("Make room for nodes: move other nodes out of the way")
        self.make_room.setToolTip(
            "When you drop, add or insert a node, nodes under it slide aside, and a node dropped "
            "onto a link pushes the nodes after it to the right."
        )
        self.make_room.setChecked(GraphScene.make_room_enabled())
        self._settings = QgsSettings
        self._make_room_key = MAKE_ROOM_KEY
        layout.addWidget(self.make_room)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Help
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.helpRequested.connect(lambda: open_help("external"))
        layout.addWidget(buttons)

    # ---- rows ---------------------------------------------------------------------------

    def _add_row(self, setting: ToolSetting, value: str) -> None:
        r = len(self.rows) * 2
        row = _Row(setting, value)
        name = QLabel(f"<b>{setting.label}</b>")
        name.setToolTip(f"Setting name: {setting.name}  (used as {{config.{setting.name}}})")
        used = used_by_text(setting.used_by)
        details = QLabel(f"{setting.description + '<br>' if setting.description else ''}Used by: {used}")
        details.setWordWrap(True)
        details.setStyleSheet(f"color: {DIM_COLOR};")
        self.grid.addWidget(name, r, 0)
        self.grid.addWidget(row.widget, r, 1)
        self.grid.addWidget(row.status, r, 2)
        self.grid.addWidget(details, r + 1, 1, 1, 2)
        details.setContentsMargins(0, 0, 0, 10)
        row.widget.fileChanged.connect(lambda *_: self._refresh_all())
        self.rows[setting.name] = row
        self._refresh(row)

    def values(self) -> dict[str, str]:
        return {name: row.value for name, row in self.rows.items()}

    def check(self, name: str) -> tuple[bool | None, str]:
        """(ok, message) for one setting with the values currently typed in.
        ok is None when the setting is empty."""
        row = self.rows[name]
        if not row.value:
            return None, "not set"
        if not row.setting.used_by:
            exists = os.path.isdir(row.value) if row.setting.kind == "folder" else os.path.isfile(row.value)
            return exists, "found" if exists else "not found"
        config = self.values()
        problems: dict[str, list[str]] = {}  # message -> tools (a pack's tools share one program)
        for m in row.setting.used_by:
            ok, msg = tool_status(m, config)
            if not ok:
                problems.setdefault(msg, []).append(m.label)
        if problems:
            return False, "\n".join(
                f"{used_by_text(labels, plain=True)}: {msg}" for msg, labels in problems.items()
            )
        return True, "found"

    def _refresh(self, row: _Row) -> None:
        ok, msg = self.check(row.setting.name)
        if ok is None:
            row.status.setText(f"<span style='color:{DIM_COLOR}'>– not set</span>")
        elif ok:
            row.status.setText(f"<span style='color:{OK_COLOR}'>✓ found</span>")
        else:
            row.status.setText(f"<span style='color:{BAD_COLOR}'>✗ not found</span>")
        row.status.setToolTip(msg)

    def _refresh_all(self) -> None:
        for row in self.rows.values():  # a tool may use several settings
            self._refresh(row)

    def _add_custom(self) -> None:
        name, ok = QInputDialog.getText(self, "Add setting", "Name, as used in a manifest ({config.NAME}):")
        name = (name or "").strip()
        if not ok or not name:
            return
        if not re.fullmatch(r"\w+", name):
            QMessageBox.warning(self, "Add setting", "Use letters, digits and _ only.")
            return
        if name in self.rows:
            self.rows[name].widget.setFocus()
            return
        self._add_row(ToolSetting(name, name.replace("_", " ").capitalize(), "file"), "")
        self.empty.hide()

    def _open_packs_folder(self) -> None:
        self._open_folder(self.user_packs_dir)

    @staticmethod
    def _open_folder(folder: str) -> None:
        os.makedirs(folder, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def accept(self) -> None:
        from ..qgis_nodes import group_library

        save_tool_config(self.values())
        group_library.set_team_library_dir(self.team_library.filePath())
        self._settings().setValue(self._make_room_key, self.make_room.isChecked())
        super().accept()
