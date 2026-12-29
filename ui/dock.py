"""The QNodes dock: graph tabs, run controls, sampling controls, editor, status and log."""

from __future__ import annotations

import html
import json
import os
import time
from dataclasses import dataclass

from qgis.core import QgsApplication, QgsLayerTreeGroup, QgsMapLayer, QgsProject, QgsSettings
from qgis.PyQt.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, QUrl, pyqtSlot
from qgis.PyQt.QtGui import QDesktopServices, QIcon, QKeySequence
from qgis.PyQt.QtWidgets import (
    QApplication,
    QComboBox,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

try:
    from qgis.PyQt.QtGui import QShortcut  # Qt 6
except ImportError:  # Qt 5
    from qgis.PyQt.QtWidgets import QShortcut

from ..core import nodegroups, support, trust, workspace
from ..core.engine import Engine, RunMode, Status
from ..core.graph import Graph, GraphError, changed_nodes
from ..core.sampling import SamplingMode, SamplingSettings, estimate_full_runtime
from ..qgis_nodes import python_nodes, runtime, styling
from ..qgis_nodes.io_nodes import EXPORT_TYPE_ID, VIEWER_TYPE_ID
from ..qgis_nodes.style_nodes import STYLE_TYPES
from ..qgis_nodes.tool_settings import tool_config
from . import theme
from .graphbar import GraphBar, full_screen_icon, icon, plugin_icon, tool_icon
from .help import open_help
from .region import PreviewRegion
from .scene import GraphScene
from .task import GraphTask
from .view import SHORTCUTS, GraphView

PREVIEW_GROUP = "QNodes Preview"
_TITLE_EVENTS = {
    QEvent.Type.NonClientAreaMouseButtonPress,
    QEvent.Type.NonClientAreaMouseButtonDblClick,
    QEvent.Type.NonClientAreaMouseMove,
    QEvent.Type.NonClientAreaMouseButtonRelease,
}
STOP_HINT_MS = 4000  # after Stop: explain the wait when the running node takes longer than this
GROUP_GRAPH_KEY = "qnodes/graph"  # custom property: which graph a preview group belongs to
PROJECT_SCOPE = "qnodes"
TRUST_KEY = "qnodes/trusted_graphs"  # fingerprints of graphs the user trusted (core/trust.py)
FILE_FILTER = "QNodes graph (*.qgn)"
HEART_ICON = os.path.join(os.path.dirname(__file__), "heart.svg")
SUPPORT_TIP = "<b>Support QNodes</b><br>QNodes is free: a tip helps keep it going"
FULL_SCREEN_TIP = "Full screen (F11): the editor fills the screen it is on. Esc or F11 to leave."


def _global_pos(event) -> QPoint:
    """A mouse event's screen position (Qt 6: globalPosition, Qt 5: globalPos)."""
    if hasattr(event, "globalPosition"):
        return event.globalPosition().toPoint()
    return event.globalPos()


SAMPLING_LABELS = [
    (SamplingMode.REGION, "Preview region"),
    (SamplingMode.RANDOM, "Random %"),
    (SamplingMode.FIRST_N, "First N features"),
    (SamplingMode.LOW_RES, "Low resolution"),
    (SamplingMode.NONE, "Full data"),
]


@dataclass(eq=False)
class GraphTab:
    """One graph of the workspace, with its own scene (undo history, results, schemas)."""

    id: str
    name: str
    scene: GraphScene
    last_run: Graph | None = None  # graph snapshot of the last finished run
    view_state: tuple | None = None  # zoom and position, restored when the tab is shown again
    # Made here (new, duplicated) or accepted in the trust prompt; graphs from a project or a
    # .qgn file are not, until the user says so (see core/trust.py).
    trusted: bool = True
    declined: str = ""  # fingerprint the user said no to: live runs do not ask again


def reveal_file(path: str) -> None:
    """Show a file in the system file manager (selected where the system can), without
    opening it: a .py file opened by the system could run instead of opening in an editor."""
    import subprocess
    import sys

    try:
        if sys.platform.startswith("win"):
            explorer = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
            subprocess.Popen([explorer, "/select,", os.path.normpath(path)])  # nosec B603
            return
        if sys.platform == "darwin":
            subprocess.Popen(["/usr/bin/open", "-R", path])  # nosec B603
            return
    except OSError:
        pass
    QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))


class QNodesDock(QDockWidget):
    def __init__(self, iface, registry, parent=None) -> None:
        super().__init__("QNodes", parent)
        self.setObjectName("QNodesDock")
        self.setWindowIcon(plugin_icon())  # shown when the dock floats
        self.iface = iface
        self.registry = registry
        self.engine = Engine(registry, config=tool_config())  # shared: cache keys are content hashes
        self.task: GraphTask | None = None
        # Runs waiting for the current one, per graph (graph id -> (mode, targets)), in order.
        self._queue: dict[str, tuple[RunMode, list[str] | None]] = {}
        # Preview layers, per (graph id, viewer node id): layer id and the result's cache key.
        self.viewer_layers: dict[tuple[str, str], str] = {}
        self.viewer_keys: dict[tuple[str, str], str] = {}
        self.last_preview_seconds: float | None = None
        self.tabs: list[GraphTab] = []
        # Graphs of the project this QNodes cannot read (e.g. made with a newer QNodes): written
        # back unchanged, in their place, when the project is saved, so opening and saving never
        # loses them. (id of the graph before it in the project or None, the saved entry)
        self._unreadable: list[tuple[str | None, dict]] = []
        self._waiting_for_index: dict[str, tuple] = {}  # point cloud layer id -> run to start after indexing
        self._index_timer = QTimer(self)
        self._index_timer.setInterval(500)
        self._index_timer.timeout.connect(self._check_indexing)
        self.active: GraphTab | None = None
        self._switching = False
        self._unseen_errors = 0
        # Before full screen: was the dock docked, and the floating window's place. None: not full screen.
        self._before_full: tuple[bool, QRect] | None = None
        self._grab: QPoint | None = None  # where a drag on the grip (empty bar space) started

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(400)
        self._debounce.timeout.connect(lambda: self.run(RunMode.AUTO))

        self.region = PreviewRegion(iface, self)
        self.region.changed.connect(self._region_changed)
        self.python_watcher = python_nodes.Watcher(registry, self)  # reloads node files when saved
        self.python_watcher.reloaded.connect(self._python_reloaded)
        self._build_ui()
        self._add_tab(workspace.next_default_name([]), Graph(registry))
        self._sync_region_ui()
        self.topLevelChanged.connect(self._floating_changed)
        self.installEventFilter(self)  # the floating window's own title bar: see eventFilter
        for grip in self._grips:
            grip.installEventFilter(self)

    # =========================================================================
    # UI
    # =========================================================================

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("QNodesRoot")
        root.setStyleSheet(theme.DOCK_QSS)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.graph_bar = GraphBar()
        self.graph_bar.currentChanged.connect(self._tab_changed)
        self.graph_bar.tabMoved.connect(self._tab_moved)
        self.graph_bar.newRequested.connect(self.new_graph)
        self.graph_bar.renameRequested.connect(self.rename_graph)
        self.graph_bar.duplicateRequested.connect(self.duplicate_graph)
        self.graph_bar.deleteRequested.connect(self.delete_graph)
        self.graph_bar.importRequested.connect(self.import_graphs)
        self.graph_bar.exportRequested.connect(self.export_graph)
        self.graph_bar.toolRequested.connect(self.export_tool)
        layout.addWidget(self.graph_bar)
        layout.addWidget(self._build_toolbar())

        self._blank_scene = GraphScene(self.registry, parent=self)  # shown only while tabs are rebuilt
        self.view = GraphView(self._blank_scene)
        self.view.stop_requested = self._escape
        self.view.full_screen_requested = self.toggle_full_screen
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("QNodesLog")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setHandleWidth(3)
        self.splitter.addWidget(self.view)
        self.splitter.addWidget(self.log_view)
        self.splitter.setCollapsible(0, False)
        self.splitter.setSizes([1, 0])
        self.splitter.splitterMoved.connect(lambda *_: self._sync_log_button())
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self._build_status_bar())
        self.setWidget(root)
        self._set_state("idle", "Ready")
        for keys, slot in (
            ("Ctrl+Return", lambda: self.run(RunMode.PREVIEW)),
            ("Ctrl+Enter", lambda: self.run(RunMode.PREVIEW)),
            ("Ctrl+Shift+Return", lambda: self.run(RunMode.FULL)),
        ):
            shortcut = QShortcut(QKeySequence(keys), root)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(slot)

    def _tool_button(self, text: str, icon_name: str | None, tip: str, name: str = "") -> QToolButton:
        b = QToolButton()
        b.setText(text)
        if name:
            b.setObjectName(name)
        if icon_name:
            b.setIcon(icon(icon_name))
        b.setToolTip(tip)
        b.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon if text else Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        return b

    def _build_toolbar(self) -> QToolBar:
        bar = QToolBar()
        bar.setObjectName("QNodesToolbar")
        bar.setIconSize(QSize(16, 16))
        bar.setMovable(False)
        bar.setStyleSheet("#QNodesToolbar::separator { background: #474747; width: 1px; margin: 5px 6px; }")

        self.add_btn = self._tool_button(
            "Add node", "mActionAdd.svg", "Add a node (Shift+A or Tab in the editor)"
        )
        self.preview_btn = self._tool_button(
            "Run preview",
            "mActionPlay.svg",
            "Run the graph's outputs on the preview sample (Ctrl+Enter)",
            "QNodesRunPreview",
        )
        self.full_btn = self._tool_button(
            "Run full",
            "mActionStart.svg",
            "Run the graph's outputs on all data, writes exports (Ctrl+Shift+Enter)",
        )
        self.cancel_btn = self._tool_button(
            "Stop",
            "mActionStop.svg",
            "Stop the current run (Esc). Finished nodes are kept and reused next time.",
            "QNodesStop",
        )
        self.cancel_btn.setEnabled(False)
        self.auto_check = self._tool_button(
            "Live",
            "mActionRefresh.svg",
            "Re-run automatically after every change (on preview data)",
            "QNodesLive",
        )
        self.auto_check.setCheckable(True)

        self.mode_combo = QComboBox()
        self.mode_combo.setToolTip("How the preview sample is taken")
        for mode, label in SAMPLING_LABELS:
            self.mode_combo.addItem(label, mode.value)
        self.fraction_spin = QDoubleSpinBox()
        self.fraction_spin.setToolTip("Share of the features (rasters: of the area) used for previews")
        self.fraction_spin.setProperty("counts", False)
        self._share, self._first_n = 10.0, 1000  # remembered per meaning of the box
        self.fraction_spin.setRange(0.1, 100.0)
        self.fraction_spin.setValue(10.0)
        self.fraction_spin.setSuffix(" %")
        self.fraction_spin.setDecimals(1)
        self.fraction_spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.fraction_spin.setFixedWidth(72)
        self.region_btn = self._tool_button("", "mActionSelectRectangle.svg", "", "QNodesRegion")
        self.region_btn.setCheckable(True)
        self.region_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        region_menu = QMenu(self.region_btn)
        region_menu.addAction(icon("mActionSelectRectangle.svg"), "Draw region on the map…", self.draw_region)
        region_menu.addAction(icon("mActionPan.svg"), "Use the current map view", self.region_from_map_view)
        self._zoom_region = region_menu.addAction(
            icon("mActionZoomToArea.svg"), "Zoom to the region", self.region.zoom_to
        )
        region_menu.addSeparator()
        self._clear_region = region_menu.addAction(
            icon("mActionDeleteSelected.svg"),
            "Clear the region (back to a share around the middle)",
            self.region.clear,
        )
        self.region_btn.setMenu(region_menu)
        self.region_btn.clicked.connect(lambda *_: self.draw_region())

        self.settings_btn = self._tool_button(
            "", "mActionOptions.svg", "Settings: where external tools are installed · Python nodes (arrow)"
        )
        self.settings_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        settings_menu = QMenu(self.settings_btn)
        settings_menu.addAction(icon("mActionOptions.svg"), "Settings…", self.open_settings)
        settings_menu.addSeparator()
        settings_menu.addAction(icon("mIconPythonFile.svg"), "New Python node file…", self.new_python_nodes)
        settings_menu.addAction(
            icon("mActionFileOpen.svg"), "Open the Python nodes folder", self.open_python_folder
        )
        settings_menu.addAction(icon("mActionRefresh.svg"), "Reload Python nodes", self.reload_python_nodes)
        self.settings_btn.setMenu(settings_menu)
        self.frame_btn = self._tool_button("", "mActionZoomFullExtent.svg", "Frame all nodes (Home)")
        self.tool_btn = self._tool_button(
            "",
            None,
            "Export this graph as a Processing tool (Processing Toolbox › QNodes)",
            "QNodesToolExport",
        )
        self.tool_btn.setIcon(tool_icon())
        self.tool_btn.clicked.connect(lambda: self.export_tool(self.graph_bar.current()))
        self.full_screen_btn = self._tool_button("", None, FULL_SCREEN_TIP, "QNodesFullScreen")
        self.full_screen_btn.setIcon(full_screen_icon())
        self.full_screen_btn.setCheckable(True)
        self.full_screen_btn.clicked.connect(lambda *_: self.toggle_full_screen())
        self.dock_back_btn = self._tool_button("", "mDockify.svg", "Dock back into QGIS", "QNodesDockBack")
        self.dock_back_btn.clicked.connect(self.dock_back)
        self.help_btn = self._tool_button(
            "", "mActionHelpContents.svg", "<b>Open the help (F1)</b><pre>" + SHORTCUTS + "</pre>"
        )
        self.support_btn = self._tool_button("Support QNodes", None, SUPPORT_TIP, "QNodesSupport")
        self.support_btn.setIcon(QIcon(HEART_ICON))
        self.support_btn.clicked.connect(lambda *_: self.show_support())

        bar.addWidget(self.add_btn)
        bar.addSeparator()
        bar.addWidget(self.preview_btn)
        bar.addWidget(self.full_btn)
        bar.addWidget(self.cancel_btn)
        bar.addSeparator()
        bar.addWidget(self.auto_check)
        bar.addSeparator()
        sample = QLabel("  Sample ")
        self._sample_label_action = bar.addWidget(sample)
        bar.addWidget(self.mode_combo)
        bar.addWidget(self.fraction_spin)
        self._region_action = bar.addWidget(self.region_btn)
        if support.enabled():
            bar.addSeparator()
            bar.addWidget(self.support_btn)
        spacer = QWidget()
        self._grips = [self.graph_bar, bar, spacer]  # empty space that moves the floating window
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        spacer.setStyleSheet("background: transparent;")
        bar.addWidget(spacer)
        bar.addWidget(self.tool_btn)
        bar.addWidget(self.frame_btn)
        self._dock_back_action = bar.addWidget(self.dock_back_btn)
        self._dock_back_action.setVisible(False)
        bar.addWidget(self.full_screen_btn)
        bar.addWidget(self.settings_btn)
        bar.addWidget(self.help_btn)

        self.preview_btn.clicked.connect(lambda: self.run(RunMode.PREVIEW))
        self.full_btn.clicked.connect(lambda: self.run(RunMode.FULL))
        self.cancel_btn.clicked.connect(self.cancel)
        self.auto_check.toggled.connect(self._live_toggled)
        self.mode_combo.currentIndexChanged.connect(self._sampling_changed)
        self.fraction_spin.valueChanged.connect(self._sampling_changed)
        self.add_btn.clicked.connect(
            lambda: self.view.open_search(
                self.view.mapToGlobal(self.view.viewport().rect().center()),
                self.view.mapToScene(self.view.viewport().rect().center()),
            )
        )
        self.frame_btn.clicked.connect(lambda: self.view.frame())
        self.help_btn.clicked.connect(lambda *_: self.show_help())
        self.settings_btn.clicked.connect(lambda *_: self.open_settings())
        self.toolbar = bar
        self._compact = False
        self._text_extra = 0  # how much wider the bar is with its button labels
        return bar

    def _labelled_buttons(self) -> list[QToolButton]:
        return [
            self.add_btn,
            self.preview_btn,
            self.full_btn,
            self.cancel_btn,
            self.auto_check,
            self.support_btn,
        ]

    def _set_compact(self, compact: bool) -> None:
        """Icons only (the labels stay in the tooltips), so a narrow dock still shows every button."""
        self._compact = compact
        styles = Qt.ToolButtonStyle
        style = styles.ToolButtonIconOnly if compact else styles.ToolButtonTextBesideIcon
        for b in self._labelled_buttons():
            b.setToolButtonStyle(style)
        self._sample_label_action.setVisible(not compact)

    def _fit_toolbar(self) -> None:
        bar = self.toolbar
        if not self._compact:
            full = bar.sizeHint().width()
            if full > bar.width():
                self._set_compact(True)
                self._text_extra = max(0, full - bar.sizeHint().width())
        elif bar.sizeHint().width() + self._text_extra <= bar.width():
            self._set_compact(False)

    def _build_status_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("QNodesStatusBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(8, 3, 6, 3)
        row.setSpacing(8)
        self.status_dot = QLabel()
        self.status_dot.setFixedSize(9, 9)
        self.status = QLabel()
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(True)
        self.progress.setFormat("%p %")
        self.progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress.setFixedSize(220, 16)
        self.progress.setToolTip("Progress of the whole run (also in QGIS's task manager)")
        self.progress.hide()
        self.elapsed = QLabel()
        self.elapsed.setToolTip("Time since the run started")
        self.elapsed.setMinimumWidth(36)
        self.elapsed.hide()
        self._run_started = 0.0
        self._clock = QTimer(self)
        self._clock.setInterval(500)
        self._clock.timeout.connect(self._tick)
        self.log_btn = QToolButton()
        self.log_btn.setText("Log")
        self.log_btn.setIcon(icon("mMessageLog.svg"))
        self.log_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.log_btn.setCheckable(True)
        self.log_btn.setToolTip("Show or hide the run log")
        self.log_btn.toggled.connect(self._toggle_log)
        row.addWidget(self.status_dot)
        row.addWidget(self.status, 1)
        row.addWidget(self.progress)
        row.addWidget(self.elapsed)
        row.addWidget(self.log_btn)
        self._grips.append(bar)
        return bar

    def open_settings(self) -> bool:
        """The settings dialog (external tool paths). True if saved."""
        from ..qgis_nodes import user_packs_dir
        from .settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.registry, self, str(user_packs_dir()))
        try:
            saved = dlg.exec() == SettingsDialog.DialogCode.Accepted
        finally:
            dlg.deleteLater()
        if saved:
            self.engine.config = tool_config()
            self.engine.failures.clear()  # tools that failed for a missing path may work now
            self.python_watcher.reload()  # the team folder may have changed
            self._message("Settings saved")
            self.graph_changed()
        return saved

    # ---- Python nodes ----------------------------------------------------------------

    def _python_reloaded(self, errors: list) -> None:
        """Node files changed: show the new node types in every graph."""
        self.engine.failures.clear()
        for tab in self.tabs:
            tab.scene._rebuild()
        count = len(self.registry.python_nodes)
        if errors:
            self._message(f"Python nodes: {len(errors)} file problem(s), see the log. {errors[0]}")
            for e in errors:
                self._log(f"Python nodes: {e}", error=True)
        else:
            self._message(f"Python nodes loaded ({count})")
        self.graph_changed()

    def reload_python_nodes(self) -> list:
        return self.python_watcher.reload()

    def new_python_nodes(self):
        """A node file from the template in your folder, shown in the file manager."""
        path = python_nodes.new_file()
        self.python_watcher.reload()
        reveal_file(str(path))
        self._message(f"New node file: {path}. Open it in your editor; QNodes reloads it when you save.")
        return path

    def open_python_folder(self) -> None:
        folder = python_nodes.user_nodes_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def show_help(self, section: str = "") -> None:
        if not open_help(section):
            self._message("The help file is missing from the plugin folder (help/index.html).")

    def show_support(self) -> None:
        """Support links (Help menu › Support QNodes)."""
        from .support_dialog import SupportDialog

        SupportDialog(self).exec()

    def _set_state(self, state: str, text: str | None = None) -> None:
        color = theme.DOCK_STATE_COLORS.get(state, theme.DOCK_STATE_COLORS["idle"])
        self.status_dot.setStyleSheet(f"background: {color}; border-radius: 4px;")
        if text is not None:
            self.status.setText(text)
            self.status.setToolTip(text)

    def _message(self, text: str) -> None:
        self.status.setText(text)
        self.status.setToolTip(text)

    def _toggle_log(self, show: bool) -> None:
        total = sum(self.splitter.sizes())
        if show:
            self.splitter.setSizes([int(total * 0.75), max(int(total * 0.25), 80)])
            self._unseen_errors = 0
        else:
            self.splitter.setSizes([total, 0])
        self._sync_log_button()

    def _sync_log_button(self) -> None:
        shown = self.splitter.sizes()[1] > 0
        if shown:
            self._unseen_errors = 0
        self.log_btn.blockSignals(True)
        self.log_btn.setChecked(shown)
        self.log_btn.blockSignals(False)
        self.log_btn.setText(f"Log ({self._unseen_errors})" if self._unseen_errors else "Log")

    def _log(self, text: str, error: bool = False) -> None:
        self.log_view.appendPlainText(text)
        if error and self.splitter.sizes()[1] == 0:
            self._unseen_errors += 1
            self._sync_log_button()

    # =========================================================================
    # graphs (tabs)
    # =========================================================================

    @property
    def scene(self) -> GraphScene:
        return self.active.scene

    @property
    def graph(self) -> Graph:
        return self.active.scene.graph

    def _tab(self, gid: str) -> GraphTab | None:
        return next((t for t in self.tabs if t.id == gid), None)

    def _names(self, exclude: GraphTab | None = None) -> list[str]:
        return [t.name for t in self.tabs if t is not exclude]

    def _add_tab(
        self,
        name: str,
        graph: Graph,
        gid: str | None = None,
        activate: bool = True,
        trusted: bool = True,
    ) -> GraphTab:
        scene = GraphScene(self.registry, parent=self)
        scene.qgis_iface = self.iface
        scene.set_graph(graph)
        tab = GraphTab(gid or workspace.new_id(), workspace.unique_name(name, self._names()), scene)
        tab.trusted = trusted
        scene.preview_layer = lambda nid, t=tab: self.preview_layer_after(t, nid)
        scene.graphEdited.connect(lambda affects, t=tab: self._edited(t, affects))
        scene.runNodeRequested.connect(lambda ids, t=tab: self.run(RunMode.PREVIEW, list(ids), t))
        scene.message.connect(self._message)
        self.tabs.append(tab)
        self._switching = True
        try:
            self.graph_bar.add_tab(tab.name)
        finally:
            self._switching = False
        if activate or self.active is None:
            self.activate(len(self.tabs) - 1)
        return tab

    def activate(self, index: int) -> None:
        """Show graph number `index`."""
        if not 0 <= index < len(self.tabs):
            return
        tab = self.tabs[index]
        if self.graph_bar.current() != index:
            self._switching = True
            try:
                self.graph_bar.tabs.setCurrentIndex(index)
            finally:
                self._switching = False
        if tab is self.active:
            return
        if self.active is not None:
            self.active.view_state = self.view.view_state()
        self.active = tab
        self.view.root_name = tab.name
        self.view.set_graph_scene(tab.scene)
        if tab.view_state is not None:
            self.view.restore_view_state(tab.view_state)
        else:
            self.view.frame()
        self.graph_changed()  # live: bring the shown graph up to date (cheap when cached)

    def _tab_changed(self, index: int) -> None:
        if not self._switching:
            self.activate(index)

    def _tab_moved(self, old: int, new: int) -> None:
        self.tabs.insert(new, self.tabs.pop(old))
        self._project_dirty()

    def default_graph(self) -> Graph:
        """A new graph starts with the two outputs: a Viewer and an Export node."""
        graph = Graph(self.registry)
        if VIEWER_TYPE_ID in self.registry:
            graph.add_node(VIEWER_TYPE_ID, position=(400.0, 0.0))
        if EXPORT_TYPE_ID in self.registry:
            graph.add_node(EXPORT_TYPE_ID, position=(400.0, 140.0))
        return graph

    def new_graph(self) -> GraphTab:
        tab = self._add_tab(workspace.next_default_name(self._names()), self.default_graph())
        self._project_dirty()
        return tab

    def rename_graph(self, index: int, name: str | None = None) -> None:
        if not 0 <= index < len(self.tabs):
            return
        tab = self.tabs[index]
        if name is None:
            name, ok = QInputDialog.getText(
                self, "Rename graph", "Name:", QLineEdit.EchoMode.Normal, tab.name
            )
            if not ok:
                return
        name = workspace.unique_name(name, self._names(exclude=tab))
        if name == tab.name:
            return
        tab.name = name
        self.graph_bar.set_tab_name(index, name)
        if tab is self.active:
            self.view.root_name = name
            self.view.update_breadcrumbs()
        group = self._preview_group(tab, create=False)
        if group is not None:
            group.setName(name)
        self._project_dirty()

    def duplicate_graph(self, index: int) -> GraphTab | None:
        if not 0 <= index < len(self.tabs):
            return None
        src = self.tabs[index]
        graph = Graph.from_dict(json.loads(json.dumps(src.scene.root.to_dict())), self.registry)
        tab = self._add_tab(
            workspace.unique_name(f"{src.name} copy", self._names()), graph, trusted=src.trusted
        )
        self._project_dirty()
        return tab

    def delete_graph(self, index: int, confirm: bool = True) -> None:
        if not 0 <= index < len(self.tabs):
            return
        tab = self.tabs[index]
        if (
            confirm
            and tab.scene.root.nodes
            and QMessageBox.question(
                self, "Delete graph", f"Delete the graph “{tab.name}”? This cannot be undone."
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self._queue.pop(tab.id, None)
        if self.task is not None and self.task.tab is tab:
            self.task.cancel()
        self._remove_previews(tab)
        if len(self.tabs) == 1:
            self._add_tab(workspace.next_default_name([]), self.default_graph(), activate=False)
        if tab is self.active:
            self.activate(index + 1 if index + 1 < len(self.tabs) else index - 1)
        self.tabs.remove(tab)
        self._switching = True
        try:
            self.graph_bar.tabs.removeTab(index)
        finally:
            self._switching = False
        tab.scene.schemas.clear()
        tab.scene.deleteLater()
        self._project_dirty()

    def import_graphs(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Import QNodes graphs", "", FILE_FILTER)
        for path in paths:
            try:
                with open(path, encoding="utf-8") as f:
                    self.import_data(json.load(f), os.path.splitext(os.path.basename(path))[0])
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "QNodes", f"Could not import {path}:\n{exc}")

    def import_data(self, data: dict, fallback_name: str = "") -> list[GraphTab]:
        """Add the graphs of a .qgn file (one graph, or a whole workspace) as new tabs."""
        entries, _ = workspace.unpack(data)
        if not entries:
            raise ValueError("not a QNodes graph")
        tabs = []
        for e in entries:
            name = (e["graph"].get("meta") or {}).get("name") or fallback_name or e["name"]
            tabs.append(self._add_tab(name, self._load(e["graph"]), trusted=False))
        self._project_dirty()
        return tabs

    def export_graph(self, index: int) -> None:
        if not 0 <= index < len(self.tabs):
            return
        tab = self.tabs[index]
        path, _ = QFileDialog.getSaveFileName(self, "Export QNodes graph", f"{tab.name}.qgn", FILE_FILTER)
        if not path:
            return
        if not path.lower().endswith(".qgn"):
            path += ".qgn"
        data = tab.scene.root.to_dict()
        data["meta"] = {**data.get("meta", {}), "name": tab.name}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        self._message(f"Exported “{tab.name}” to {path}")

    def export_tool(self, index: int, ask=None, confirm=None) -> str | None:
        """Save the graph as a library group, which is a Processing tool; returns the tool id.
        `ask(dialog)` / `confirm(text)` replace the dialogs (tests)."""
        if not 0 <= index < len(self.tabs):
            return None
        from ..core import grouplib
        from ..core.graphtool import GraphToolError, graph_to_group, plan
        from ..qgis_nodes import group_library
        from .tool_export import ExportToolDialog

        tab = self.tabs[index]
        root = tab.scene.root
        p = plan(root)
        if not p.results:
            QMessageBox.information(
                self,
                "Export as Processing tool",
                "Add a viewer or an export first: they say what the tool gives back.",
            )
            return None
        saved = root.meta.get("tool") if isinstance(root.meta.get("tool"), dict) else {}
        dialog = ExportToolDialog(root, p, tab.name, group_library.folders(), saved, self)
        if not (ask(dialog) if ask else dialog.exec()):
            return None
        v = dialog.values()
        try:
            copy, gid = graph_to_group(
                root, v["name"] or tab.name, [tuple(x) for x in v["params"]], v["names"]
            )
        except GraphToolError as exc:
            QMessageBox.warning(self, "Export as Processing tool", str(exc))
            return None
        library = grouplib.current()
        try:
            path = library.save(copy, gid, v["folder"])
        except FileExistsError as exc:
            text = f"{exc} already holds a group or tool of this name. Replace it?"
            if not (confirm(text) if confirm else self._ask_replace(text)):
                return None
            path = library.save(copy, gid, v["folder"], overwrite=True)
        root.meta["tool"] = {k: v[k] for k in ("name", "library", "names", "params")}
        self._project_dirty()
        tool_id = self._tool_id(gid)
        self._message(
            f"“{copy.groups[gid].name}” is a Processing tool now: "
            f"Processing Toolbox › QNodes › {v['library']}"
            + (f" ({tool_id})" if tool_id else "")
            + f". Saved to {path}"
        )
        return tool_id

    def _ask_replace(self, text: str) -> bool:
        buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        return (
            QMessageBox.question(self, "Export as Processing tool", text, buttons)
            == QMessageBox.StandardButton.Yes
        )

    @staticmethod
    def _tool_id(gid: str) -> str:
        from qgis.core import QgsApplication

        provider = QgsApplication.processingRegistry().providerById("qnodes")
        if provider is None:
            return ""
        return next(
            (a.id() for a in provider.algorithms() if getattr(a, "entry", None) and a.entry.id == gid), ""
        )

    def _load(self, data: dict) -> Graph:
        graph = Graph.from_dict(data, self.registry)
        missing = graph.missing_types()
        if missing:
            self._log(
                "Missing node types (install their node packs): " + ", ".join(sorted(missing)), error=True
            )
        return graph

    def load_graph(self, data: dict) -> None:
        """Replace the shown graph (kept for scripts; the UI imports into a new tab)."""
        self.scene.set_graph(self._load(data))
        self.active.last_run = None
        self.active.trusted = False
        self._drop_stale_viewers()
        self.view.frame()
        self.graph_changed()

    def _edited(self, tab: GraphTab, affects_results: bool) -> None:
        self._project_dirty()
        if affects_results:
            self._drop_stale_viewers()
            if tab is self.active:
                self.graph_changed()

    @staticmethod
    def _project_dirty() -> None:
        QgsProject.instance().setDirty(True)

    # =========================================================================
    # running
    # =========================================================================

    def sampling(self) -> SamplingSettings:
        mode = SamplingMode(self.mode_combo.currentData())
        if mode == SamplingMode.NONE:
            return SamplingSettings.full()
        if mode == SamplingMode.FIRST_N:
            return SamplingSettings(mode=mode, first_n=self._first_n)
        if mode == SamplingMode.REGION and self.region.is_set:
            return SamplingSettings(
                mode=mode, fraction=self._share / 100.0, region=self.region.rect, region_crs=self.region.crs
            )
        return SamplingSettings(mode=mode, fraction=self._share / 100.0)

    # ---- the drawn preview region ---------------------------------------------------------

    def draw_region(self) -> None:
        """Drag a rectangle on the map: previews only use the data inside it."""
        self._set_region_mode()
        if self.region.draw():
            self._message("Drag a rectangle on the map: previews use only the data inside it.")
        else:
            self._message("There is no map to draw on.")
        self._sync_region_ui()

    def region_from_map_view(self) -> None:
        self._set_region_mode()
        self.region.use_map_view()

    def _set_region_mode(self) -> None:
        index = self.mode_combo.findData(SamplingMode.REGION.value)
        if index >= 0 and self.mode_combo.currentIndex() != index:
            self.mode_combo.setCurrentIndex(index)

    def _region_changed(self) -> None:
        self._sync_region_ui()
        self._project_dirty()
        self.graph_changed()

    def _sync_region_ui(self) -> None:
        mode = SamplingMode(self.mode_combo.currentData())
        drawn = self.region.is_set
        on_region = mode == SamplingMode.REGION
        self._region_action.setVisible(on_region)
        self.region.show(on_region)
        self.region_btn.setChecked(drawn or self.region.drawing)
        self._zoom_region.setEnabled(drawn)
        self._clear_region.setEnabled(drawn)
        if drawn:
            tip = "<b>Previews use the drawn region</b> (dashed on the map). Click: draw again; arrow: more."
        else:
            tip = (
                "<b>Draw the preview region on the map</b>: previews use only the data inside it.<br>"
                "Without one, previews take a box around the middle of each input."
            )
        self.region_btn.setToolTip(tip)
        if not self.fraction_spin.property("counts"):
            self.fraction_spin.setEnabled(mode != SamplingMode.NONE and not (on_region and drawn))
            self.fraction_spin.setToolTip(
                "Not used: the drawn region decides"
                if on_region and drawn
                else "Share of the features (rasters: of the area) used for previews"
            )

    def _sampling_changed(self, *_):
        """The box next to the mode is a share (%) or, for "First N features", a count."""
        mode = SamplingMode(self.mode_combo.currentData())
        spin = self.fraction_spin
        count = mode == SamplingMode.FIRST_N
        if spin.property("counts") != count:  # switch what the box shows
            spin.setProperty("counts", count)
            spin.blockSignals(True)
            if count:
                spin.setDecimals(0)
                spin.setRange(1, 10_000_000)
                spin.setSuffix("")
                spin.setValue(self._first_n)
                spin.setToolTip("Number of features per input layer used for previews")
            else:
                spin.setDecimals(1)
                spin.setRange(0.1, 100.0)
                spin.setSuffix(" %")
                spin.setValue(self._share)
                spin.setToolTip("Share of the features (rasters: of the area) used for previews")
            spin.blockSignals(False)
        elif count:
            self._first_n = int(spin.value())
        else:
            self._share = spin.value()
        spin.setEnabled(mode != SamplingMode.NONE)
        self._sync_region_ui()
        self.graph_changed()

    def _live_toggled(self, on: bool) -> None:
        if on:
            self.graph_changed()

    def graph_changed(self) -> None:
        """Call after every edit; triggers a debounced live run when enabled."""
        if self.auto_check.isChecked():
            self._debounce.start()

    def run(self, mode: RunMode, targets: list[str] | None = None, tab: GraphTab | None = None) -> None:
        """Run `targets` of a graph (default: the shown graph's connected Viewer/Export
        nodes) and what feeds them. Nodes that lead to no output never run, and
        nodes whose inputs did not change come from the cache."""
        tab = tab or self.active
        if tab is None or tab not in self.tabs:
            return
        if self.task is not None:
            # Never two runs at once: they share the result cache. The new run
            # waits; the current one is stopped only when its work is now useless.
            queued = self._queue.get(tab.id)
            if not (queued and queued[0] != RunMode.AUTO and mode == RunMode.AUTO):
                self._queue.pop(tab.id, None)
                self._queue[tab.id] = (mode, targets)
            if self._should_cancel(mode, tab):
                running = self.task
                if running.tab is not tab and running.tab in self.tabs:
                    # Stopped for another graph: that graph's run comes back after it.
                    self._queue.setdefault(
                        running.tab.id, (running.mode, None if running.scope_all else running.targets)
                    )
                running.cancel()
            return
        try:
            graph = self._flat(tab)  # groups expanded: what really runs
        except GraphError as exc:
            self._set_state("error", f"Cannot run: {exc}")
            self._start_next()
            return
        scope_all = targets is None
        if scope_all:
            targets = graph.output_nodes()
        if not targets:
            tab.scene.apply_results({}, clear_others=True)
            if tab is self.active:
                self._set_state(
                    "idle",
                    "Nothing to run: connect a node to a Viewer or Export node" if graph.nodes else "Ready",
                )
            self._start_next()
            return
        order = graph.topological_order(targets)
        if not self._trust_run(tab, graph, order, mode):
            self._start_next()
            return
        self.engine.config = tool_config()
        sampling = self.sampling()
        resources = runtime.prepare_resources(graph, order)  # main thread: copies of project layers
        self._run_after_indexing(tab, resources, mode, targets)
        task = GraphTask(
            self.engine,
            graph.to_dict(),
            mode,
            sampling,
            targets,
            resources,
            unchanged=self._shown_viewers(tab),
        )
        task.scope_all = scope_all
        task.tab = tab
        self.task = task
        tab.scene.mark_running(self._likely_to_run(tab, graph, order))
        task.log.connect(self._log)
        # Bound slots on the dock: Qt queues these worker-thread signals to the main thread.
        task.progressChanged.connect(self._progress)
        task.nodeStarted.connect(self._node_started)
        task.nodeProgress.connect(self._node_progress)
        task.nodeDone.connect(self._node_done)
        task.taskCompleted.connect(lambda: self._finished(task))
        task.taskTerminated.connect(lambda: self._finished(task))
        self.cancel_btn.setEnabled(True)
        self.progress.setValue(0)
        self.progress.show()
        self._run_started = time.perf_counter()
        self._tick()
        self.elapsed.show()
        self._clock.start()
        self._set_state("running", self._running_text(task))
        QgsApplication.taskManager().addTask(task)

    def _run_after_indexing(self, tab: GraphTab, resources: dict, mode: RunMode, targets) -> None:
        """Point clouds QGIS is still indexing are not read (their input node says so).
        Run again by itself when the indexing is done (checked by a timer: the indexing
        reports from its own thread)."""
        for ref in resources.get(runtime.INDEXING_KEY) or {}:
            self._waiting_for_index[ref] = (tab, mode, targets)
        if self._waiting_for_index and not self._index_timer.isActive():
            self._index_timer.start()

    def _check_indexing(self) -> None:
        project = QgsProject.instance()
        for ref, (tab, mode, targets) in list(self._waiting_for_index.items()):
            layer = project.mapLayer(ref)
            if layer is not None and runtime.still_indexing(layer):
                continue
            del self._waiting_for_index[ref]
            if layer is not None and tab in self.tabs:
                self.run(mode, targets, tab)
        if not self._waiting_for_index:
            self._index_timer.stop()

    # ---- trust: graphs from elsewhere ask before running tools, writing files, ... -----

    @staticmethod
    def trusted_prints() -> list[str]:
        try:
            value = json.loads(QgsSettings().value(TRUST_KEY, "[]") or "[]")
        except (TypeError, ValueError):
            return []
        return [str(v) for v in value] if isinstance(value, list) else []

    def _flat(self, tab: GraphTab) -> Graph:
        """The tab's graph as it runs: group nodes expanded into their inner nodes."""
        return nodegroups.flatten(tab.scene.root).graph

    def _remember_trust(self, tab: GraphTab) -> None:
        try:
            graph = self._flat(tab)
        except GraphError:
            return
        found = trust.risks(graph, self.registry)
        if not found:
            return
        prints = self.trusted_prints()
        fp = trust.fingerprint(graph, found)
        if fp not in prints:
            QgsSettings().setValue(TRUST_KEY, json.dumps(trust.remember(prints, fp)))

    def _risk_lines(self, tab: GraphTab, found: list[trust.Risk]) -> list[str]:
        manifests = getattr(self.registry, "manifests", {}) or {}
        graph = self._flat(tab)
        lines = []
        for r in found:
            line = f"{r.node_name}: {r.what}"
            node = graph.nodes.get(r.node_id)
            manifest = manifests.get(node.type_id) if node is not None else None
            if manifest is not None:
                from ..core.manifest import ManifestError, resolve_executable

                try:
                    line += f" ({resolve_executable(manifest, tool_config())})"
                except (ManifestError, KeyError, ValueError, AttributeError):
                    pass
            lines.append(line)
        return lines

    def confirm_trust(self, tab: GraphTab, found: list[trust.Risk]) -> bool:
        """Ask before a graph from a project or file runs what needs trust (tests replace it)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("QNodes: run this graph?")
        items = "".join(f"<li>{html.escape(line)}</li>" for line in self._risk_lines(tab, found))
        box.setText(
            f"<b>“{html.escape(tab.name)}” comes from a project or a file.</b><br>"
            f"Before it runs, check what it will do on this computer:<ul>{items}</ul>"
            "Run it only if you trust where it came from. Your answer is remembered "
            "until these nodes change."
        )
        run = box.addButton("Run", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Don't run", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(box.buttons()[-1])
        box.exec()
        return box.clickedButton() is run

    def _trust_run(self, tab: GraphTab, graph: Graph, order: list[str], mode: RunMode) -> bool:
        """True when the run may go ahead (asks the user when needed). `graph`: flattened."""
        found = trust.risks(graph, self.registry, order)
        if not found or tab.trusted:
            return True
        fp = trust.fingerprint(graph, trust.risks(graph, self.registry))
        if fp in self.trusted_prints():
            return True
        if mode == RunMode.AUTO and tab.declined == fp:
            ok = False  # said no already: live edits do not ask again; Run does
        else:
            ok = self.confirm_trust(tab, found)
        if ok:
            tab.trusted, tab.declined = True, ""
            self._remember_trust(tab)
            return True
        tab.declined = fp
        if tab is self.active:
            self._set_state("idle", "Not run: this graph is not trusted yet. Press Run to review it.")
        self._log(f"“{tab.name}” was not run: not trusted ({len(found)} node(s) need trust)")
        return False

    @pyqtSlot(float)
    def _progress(self, value: float) -> None:
        if self.sender() is self.task:
            self.progress.setValue(int(value))

    def _tick(self) -> None:
        seconds = int(time.perf_counter() - self._run_started)
        self.elapsed.setText(f"{seconds // 60}:{seconds % 60:02d}")

    def _running_text(
        self, task: GraphTask, node_id: str | None = None, index: int = 0, total: int = 0
    ) -> str:
        where = "" if task.tab is self.active else f"“{task.tab.name}”: "
        text = f"{where}Running {task.mode.value} ({task.sampling.label() or 'full data'})"
        node = task.graph.nodes.get(node_id) if node_id else None
        if node is not None:
            node_type = self.registry.get(node.type_id) if node.type_id in self.registry else None
            name = node.label or (node_type.label if node_type else node.type_id)
            text += f" · {name} ({index + 1} of {total})"
        return text + "…"

    def _task_item(self, node_id: str):
        """(task, node item) for a signal from the running task, if its graph is still open."""
        task = self.sender()
        if task is not self.task or task.tab not in self.tabs:
            return task, None
        return task, task.tab.scene.item_for(node_id)

    @pyqtSlot(str, int, int)
    def _node_started(self, node_id: str, index: int, total: int) -> None:
        task, _ = self._task_item(node_id)
        if task is self.task and not task.isCanceled():
            self.status.setText(self._running_text(task, node_id, index, total))

    @pyqtSlot(str, float)
    def _node_progress(self, node_id: str, percent: float) -> None:
        _, item = self._task_item(node_id)
        if item is not None:
            if item.status != "running":
                item.set_status("running")
            item.set_progress(percent)

    @pyqtSlot(str, object)
    def _node_done(self, node_id: str, result) -> None:
        """Show each node's result as soon as it has one, not only at the end of the run."""
        task, item = self._task_item(node_id)
        if item is None or result.status == Status.CANCELED:
            return
        task.tab.scene.result_arrived(node_id, result)

    def _start_next(self) -> None:
        while self._queue and self.task is None:
            gid = next(iter(self._queue))
            mode, targets = self._queue.pop(gid)
            tab = self._tab(gid)
            if tab is not None:
                self.run(mode, targets, tab)

    def _should_cancel(self, mode: RunMode, tab: GraphTab) -> bool:
        """Stop the running task for a new run? Only when what it computes is outdated."""
        task = self.task
        if mode != RunMode.AUTO:
            return True  # an explicit run replaces whatever is running
        if task.mode != RunMode.AUTO or task.tab is not tab:
            return False  # live edits never interrupt an explicit run or another graph's run
        if task.sampling.cache_key() != self.sampling().cache_key():
            return True
        needed = set(task.graph.topological_order(task.targets))
        return bool(needed & changed_nodes(task.graph, self._flat(tab)))

    def _likely_to_run(self, tab: GraphTab, graph: Graph, order: list[str]) -> list[str]:
        """Nodes to show as running: those edited since the last run or without a result.
        The others will come from the cache, so they keep their status. Flattened ids."""
        if tab.last_run is None:
            return order
        dirty = changed_nodes(tab.last_run, graph)
        known = tab.scene.results
        return [
            nid
            for nid in order
            if nid in dirty
            or nid not in tab.last_run.nodes
            or (nid not in known or known[nid].status not in (Status.OK, Status.CACHED))
        ]

    def cancel(self) -> None:
        """Stop the running graph and drop waiting runs. Safe at any moment: nodes
        finished before the stop keep their (cached) results, the stopped node's
        partial result is thrown away, and exports never leave half-written files."""
        self._queue.clear()
        task = self.task
        self.cancel_btn.setEnabled(False)
        if task is None or task.isCanceled():
            return
        task.cancel()
        self._set_state("warning", self._stopping_text(task))
        # Most nodes stop within a moment; tell the user when one takes longer.
        QTimer.singleShot(STOP_HINT_MS, lambda: self._still_stopping(task))

    def _escape(self) -> bool:
        if self.task is None or self.task.isCanceled():
            if self.is_full_screen():
                self.toggle_full_screen()
                return True
            return False
        self.cancel()
        return True

    # =========================================================================
    # Floating window and full screen
    # =========================================================================

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if obj is self:
            # Floating, the editor is a normal window: leave its title bar to the system (drag a
            # maximized window off to another screen, snap, double-click to maximize). Qt's dock
            # dragging would take the press and fight the system's move.
            return self.isWindow() and self.windowType() == Qt.WindowType.Window and kind in _TITLE_EVENTS
        if obj is getattr(self, "toolbar", None) and kind in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            self._fit_toolbar()
        if obj in self._grips and self.isFloating():
            return self._grip_event(event)
        return False

    def _grip_event(self, event) -> bool:
        """Empty space in the bars works like a title bar: drag to move (full screen: to the screen
        under the mouse), double-click to maximize or restore."""
        kind = event.type()
        left = Qt.MouseButton.LeftButton
        if kind == QEvent.Type.MouseButtonDblClick and event.button() == left:
            self._grab = None
            if self.is_full_screen():
                pass
            elif self.isMaximized():
                self.showNormal()
            else:
                self.showMaximized()
            return True
        if kind == QEvent.Type.MouseButtonPress and event.button() == left:
            self._grab = _global_pos(event)
            return True
        if kind == QEvent.Type.MouseMove and self._grab is not None and event.buttons() & left:
            here = _global_pos(event)
            if self.is_full_screen():
                self._full_screen_on(QApplication.screenAt(here))
            elif (here - self._grab).manhattanLength() >= QApplication.startDragDistance():
                self._grab = None
                handle = self.windowHandle()
                if handle is not None:
                    handle.startSystemMove()  # the system's move: snap, other screens, un-maximize
            return True
        if kind == QEvent.Type.MouseButtonRelease and self._grab is not None:
            self._grab = None
            return True
        return False

    def _full_screen_on(self, screen) -> None:
        """Full screen on another screen."""
        if screen is None or screen == self.screen():
            return
        self.showNormal()
        self.setGeometry(screen.availableGeometry().adjusted(40, 40, -40, -40))
        self.showFullScreen()

    def _floating_changed(self, floating: bool) -> None:
        self._dock_back_action.setVisible(floating)
        if floating:
            self._as_window()
        else:
            QTimer.singleShot(0, self._relayout_main)

    def _relayout_main(self) -> None:
        """Qt docks a dock that was floated from code (float button, title double-click, ours) without
        laying out the main window again: the dock stays at its old floating place until QGIS is
        resized. Applying the main window's layout again puts it where it belongs."""
        main = self.parentWidget()
        if self.isFloating() or not isinstance(main, QMainWindow) or main.layout() is None:
            return
        layout = main.layout()
        geometry = layout.geometry()
        layout.setGeometry(QRect())
        layout.setGeometry(geometry)
        self.raise_()  # the current tab when it shares its place with other panels

    def dock_back(self) -> None:
        """Back into QGIS from a floating or full screen window."""
        if self._before_full is not None:
            self._before_full = (True, self._before_full[1])
            self.toggle_full_screen()
            return
        self.setFloating(False)
        self._relayout_main()

    def _as_window(self) -> None:
        """A floating dock is a Qt tool window: no maximize button, Windows snap ignores it. Make it a
        normal window (still owned by QGIS, so it stays above it) that can be maximized on any screen.
        Waits for the mouse: changing the window while it is dragged would drop the drag."""
        if not self.isFloating() or self.windowType() == Qt.WindowType.Window:
            return
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            QTimer.singleShot(150, self._as_window)
            return
        geometry = self.geometry()
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.CustomizeWindowHint  # without it Windows greys out the maximize button
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setGeometry(geometry)
        self.show()

    def is_full_screen(self) -> bool:
        return self._before_full is not None

    def toggle_full_screen(self) -> None:
        """F11 / toolbar: the editor fills the screen it is on; again (or Esc) puts it back."""
        if self._before_full is None:
            docked = not self.isFloating()
            centre = self.mapToGlobal(self.rect().center())
            self._before_full = (docked, self.geometry())
            if docked:
                self.setFloating(True)
            self._as_window()
            if docked:  # stay on the screen the dock was on
                screen = QApplication.screenAt(centre) or self.screen()
                self.setGeometry(screen.availableGeometry().adjusted(40, 40, -40, -40))
            self.showFullScreen()
            self.raise_()
            self.activateWindow()
        else:
            docked, geometry = self._before_full
            self._before_full = None
            self.showNormal()
            if docked:
                self.setFloating(False)
                self._relayout_main()
            else:
                self.setGeometry(geometry)
        on = self._before_full is not None
        self.full_screen_btn.setChecked(on)
        self.full_screen_btn.setIcon(full_screen_icon(on))
        self.full_screen_btn.setToolTip("Leave full screen (F11 or Esc)" if on else FULL_SCREEN_TIP)
        self.view.setFocus()

    def _node_name(self, task: GraphTask, node_id: str | None) -> str:
        node = task.graph.nodes.get(node_id) if node_id else None
        if node is None:
            return ""
        node_type = self.registry.get(node.type_id) if node.type_id in self.registry else None
        return node.label or (node_type.label if node_type else node.type_id)

    def _stopping_text(self, task: GraphTask) -> str:
        name = self._node_name(task, task.current_node)
        return f"Stopping… waiting for “{name}” to finish its current step" if name else "Stopping…"

    def _still_stopping(self, task: GraphTask) -> None:
        if task is not self.task:
            return  # already stopped
        name = self._node_name(task, task.current_node) or "The running step"
        self._set_state(
            "warning",
            f"Still stopping: “{name}” can't be interrupted mid-step. "
            "Its result will be thrown away; you can keep editing meanwhile.",
        )

    def shutdown(self) -> None:
        """Plugin unload / QGIS exit: stop runs and free cached layers safely."""
        self.region.dispose()
        self.python_watcher.stop()
        self._index_timer.stop()
        self._waiting_for_index.clear()
        self.cancel()
        if self.task is not None:
            self.task.waitForFinished(5000)
            self.task = None
        for tab in self.tabs:
            tab.scene.schemas.clear()  # preview layers must go before QGIS shuts down
            # Run results hold every node's output layers: let them go now too, not when
            # Python cleans up after QGIS (a file layer freed then can crash QGIS 3).
            runtime.reclaim(
                runtime.layers_in_value([o for r in tab.scene.results.values() for o in r.outputs.values()])
            )
            tab.scene.results = {}
        runtime.dispose(self.engine)

    def _finished(self, task: GraphTask) -> None:
        runtime.free_resources(task.resources)
        tab = task.tab if task.tab in self.tabs else None
        if tab is not None:
            # Before another run can start: note the fields/bands of every result for the pickers.
            tab.scene.capture_outputs(task.results)
            if not task.isCanceled():
                tab.last_run = task.graph
        if task is self.task:
            self.task = None
            self.cancel_btn.setEnabled(False)
            self.progress.hide()
            self.elapsed.hide()
            self._clock.stop()
        superseded = task.isCanceled() and bool(self._queue)
        if tab is not None:
            if superseded:
                tab.scene.apply_results({})  # its nodes are no longer running; a new run follows
            else:
                self._report(task, tab)
        self._start_next()

    def _report(self, task: GraphTask, tab: GraphTab) -> None:
        results = task.results
        errors = {nid: r.error for nid, r in results.items() if r.status == Status.ERROR}
        for nid, err in errors.items():
            node = task.graph.nodes.get(nid)
            label = (node.label or node.type_id) if node else nid
            self._log(f"[{tab.name} · {label}] {err}", error=True)
        self._publish_viewers(task, tab)
        tab.scene.apply_results(results, clear_others=task.scope_all)

        ran = sum(1 for r in results.values() if r.status == Status.OK)
        reused = sum(1 for r in results.values() if r.status == Status.CACHED)
        blocked = sum(1 for r in results.values() if r.status == Status.BLOCKED)
        parts = [f"{task.mode.value} finished in {task.seconds:.1f}s", f"{ran} ran, {reused} unchanged"]
        if not task.sampling.is_full:
            self.last_preview_seconds = task.seconds
            est = estimate_full_runtime(task.seconds, task.sampling)
            if est is not None:
                parts.append(f"full run ≈ {est:.0f}s (estimate)")
        if blocked:
            parts.append(f"{blocked} waiting for Run preview / Run full")
        if errors:
            parts.append(f"{len(errors)} error(s), see Log")
        if task.isCanceled():
            kept = ran + reused
            parts = [f"Stopped after {task.seconds:.1f}s"]
            if kept:
                parts.append(f"{kept} finished node{'s' if kept != 1 else ''} kept (reused next run)")
        state = "error" if errors else "warning" if blocked or task.isCanceled() else "ok"
        where = "" if tab is self.active else f"“{tab.name}”: "
        self._set_state(state, where + " · ".join(parts))

    # ---- preview layers (viewers) ------------------------------------------------------

    def _preview_group(self, tab: GraphTab, create: bool = True) -> QgsLayerTreeGroup | None:
        """The layer-tree group of a graph's viewers: QNodes Preview › <graph name>."""
        root = QgsProject.instance().layerTreeRoot()
        top = root.findGroup(PREVIEW_GROUP)
        if top is None:
            if not create:
                return None
            top = root.insertGroup(0, PREVIEW_GROUP)
        for child in top.children():
            if isinstance(child, QgsLayerTreeGroup) and child.customProperty(GROUP_GRAPH_KEY) == tab.id:
                return child
        if not create:
            return None
        group = top.addGroup(tab.name)
        group.setCustomProperty(GROUP_GRAPH_KEY, tab.id)
        return group

    def _publish_viewers(self, task: GraphTask, tab: GraphTab) -> None:
        project = QgsProject.instance()
        for nid, node in task.graph.nodes.items():
            if node.type_id != VIEWER_TYPE_ID:
                continue
            result = task.results.get(nid)
            if result is None or not result.has_outputs:
                continue
            layer = result.outputs.get("layer")
            if not isinstance(layer, QgsMapLayer):
                continue  # unchanged viewers come back without a layer: the old one stays
            key = (tab.id, nid)
            self.viewer_keys[key] = result.cache_key
            group = self._preview_group(tab)
            old_id = self.viewer_layers.pop(key, None)
            old = project.mapLayer(old_id) if old_id else None
            index, visible = len(group.children()), True
            if old is not None:
                # Same look (also what the user changed in QGIS), place and visibility as before.
                try:
                    styling.carry_over_style(old, layer)
                except Exception as exc:  # a style problem must never lose the result
                    self._log(f"[{tab.name}] could not keep the preview style: {exc}", error=True)
                old_node = group.findLayer(old_id)
                if old_node is not None and old_node.parent() is group:
                    index = group.children().index(old_node)
                    visible = old_node.itemVisibilityChecked()
            label = result.sampling_label
            layer.setName(
                f"{node.label or 'Viewer'}{f' [{label}]' if label and label not in layer.name() else ''}"
            )
            project.addMapLayer(layer, False)
            group.insertLayer(index, layer).setItemVisibilityChecked(visible)
            if old is not None:
                project.removeMapLayer(old_id)
            self.viewer_layers[key] = layer.id()

    def preview_layer_after(self, tab: GraphTab, node_id: str) -> QgsMapLayer | None:
        """The preview layer of a Viewer fed by `node_id` through Style/Labels nodes only:
        the same data as the node's output, as much of it as the preview shows."""
        project = QgsProject.instance()
        graph = self._flat(tab)
        todo, seen = [tab.scene.flat_id(node_id)], set()
        while todo:
            nid = todo.pop()
            if nid in seen:
                continue
            seen.add(nid)
            for link in graph.links:
                if link.from_node != nid or link.to_node not in graph.nodes:
                    continue
                target = graph.nodes[link.to_node]
                if target.type_id == VIEWER_TYPE_ID:
                    layer = project.mapLayer(self.viewer_layers.get((tab.id, target.id), ""))
                    if layer is not None:
                        return layer
                elif target.type_id in STYLE_TYPES:
                    todo.append(target.id)
        return None

    def _shown_viewers(self, tab: GraphTab) -> dict[str, str]:
        """Viewers whose layer is still on the map: not re-run while their input is unchanged."""
        project = QgsProject.instance()
        return {
            nid: key
            for (gid, nid), key in self.viewer_keys.items()
            if gid == tab.id and project.mapLayer(self.viewer_layers.get((gid, nid), "")) is not None
        }

    def _drop_stale_viewers(self) -> None:
        """Remove the preview layers of viewers that were deleted or disconnected."""
        live = {(t.id, nid) for t in self.tabs for nid in self._flat(t).output_nodes()}
        for key in [k for k in self.viewer_layers if k not in live]:
            self._remove_preview(key)

    def _remove_preview(self, key: tuple[str, str]) -> None:
        project = QgsProject.instance()
        layer_id = self.viewer_layers.pop(key, None)
        self.viewer_keys.pop(key, None)
        if layer_id and project.mapLayer(layer_id):
            project.removeMapLayer(layer_id)

    def _remove_previews(self, tab: GraphTab) -> None:
        for key in [k for k in self.viewer_layers if k[0] == tab.id]:
            self._remove_preview(key)
        group = self._preview_group(tab, create=False)
        if group is None or group.parent() is None:
            return
        if group.children():
            # The user put their own layers or groups in here: removing the group would remove
            # those layers from the project. Keep it for them, as an ordinary group.
            group.removeCustomProperty(GROUP_GRAPH_KEY)
        else:
            group.parent().removeChildNode(group)

    # =========================================================================
    # project persistence
    # =========================================================================

    def workspace_data(self) -> dict:
        entries = [{"id": t.id, "name": t.name, "graph": t.scene.root.to_dict()} for t in self.tabs]
        active_id = self.active.id if self.active in self.tabs else None
        for before, entry in self._unreadable:  # in project order: each after the graph before it
            ids = [e["id"] for e in entries]
            at = 0 if before is None else ids.index(before) + 1 if before in ids else len(entries)
            entries.insert(at, entry)
        ids = [e["id"] for e in entries]
        return workspace.pack(entries, ids.index(active_id) if active_id in ids else 0)

    def write_to_project(self, *_):
        project = QgsProject.instance()
        project.writeEntry(PROJECT_SCOPE, "graphs", json.dumps(self.workspace_data()))
        # Which layer shows which Viewer, by layer id (kept by the project). Not a mark on the layer:
        # QGIS's Duplicate Layer would copy it, and the next run would replace the user's copy.
        shown = [[gid, nid, lid] for (gid, nid), lid in self.viewer_layers.items() if project.mapLayer(lid)]
        project.writeEntry(PROJECT_SCOPE, "previews", json.dumps(shown))
        self.region.write(project, PROJECT_SCOPE)
        for tab in self.tabs:  # reopening the project does not ask about your own graphs
            if tab.trusted:
                self._remember_trust(tab)
        project.removeEntry(PROJECT_SCOPE, "graph")  # single-graph format of older versions

    def project_cleared(self, *_):
        """New project or project closed: the graphs belonged to the old one."""
        if self.tabs:
            self.read_from_project()

    def read_from_project(self, *_):
        self.cancel()
        if self.task is not None:
            self.task.waitForFinished(5000)
            self.task = None
        runtime.dispose(self.engine)  # cached results belong to the previous project
        project = QgsProject.instance()
        entries, active = [], 0
        for key in ("graphs", "graph"):
            text, ok = project.readEntry(PROJECT_SCOPE, key, "")
            if ok and text:
                try:
                    entries, active = workspace.unpack(json.loads(text))
                except ValueError as exc:
                    self._log(f"Could not read the project's graphs: {exc}", error=True)
                break
        self._reset_tabs()
        self._unreadable = []
        active_tab, before = 0, None
        for i, e in enumerate(entries):
            try:
                graph = self._load(e["graph"])
            except GraphError as exc:
                self._unreadable.append((before, e))
                self._log(
                    f"The graph “{e['name']}” could not be opened: {exc}. It stays in the project unchanged.",
                    error=True,
                )
            else:
                if i == active:  # `active` counts every saved graph, the tabs only readable ones
                    active_tab = len(self.tabs)
                self._add_tab(e["name"], graph, gid=e["id"], activate=False, trusted=False)
            before = e["id"]
        self._adopt_previews(project)
        if not self.tabs:
            self._add_tab(workspace.next_default_name([]), self.default_graph(), activate=False)
        self.active = None
        self.activate(active_tab if active_tab < len(self.tabs) else 0)
        self.region.read(project, PROJECT_SCOPE)
        self._sync_region_ui()

    def _adopt_previews(self, project: QgsProject) -> None:
        """Preview layers saved with the project belong to their Viewers again: the next run
        replaces each one (keeping its look and place) instead of adding a second layer."""
        text, ok = project.readEntry(PROJECT_SCOPE, "previews", "")
        try:
            shown = json.loads(text) if ok and text else []
        except ValueError:
            shown = []
        ids = {t.id for t in self.tabs}
        for item in shown if isinstance(shown, list) else []:
            if isinstance(item, list) and len(item) == 3 and all(isinstance(v, str) for v in item):
                gid, nid, lid = item
                if gid in ids and project.mapLayer(lid) is not None:
                    self.viewer_layers[(gid, nid)] = lid
        self._drop_stale_viewers()  # previews of Viewers that are gone

    def _reset_tabs(self) -> None:
        """Forget every graph (the previous project's preview layers are gone with it)."""
        self._queue.clear()
        self.viewer_layers.clear()
        self.viewer_keys.clear()
        old = self.tabs
        self.tabs = []
        self.active = None
        self.view.set_graph_scene(self._blank_scene)
        self._switching = True
        try:
            while self.graph_bar.count():
                self.graph_bar.tabs.removeTab(0)
        finally:
            self._switching = False
        for tab in old:
            tab.scene.schemas.clear()
            tab.scene.deleteLater()
