"""The graph tabs above the editor: switch, add, rename, duplicate, delete, import/export."""

from __future__ import annotations

import os

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QHBoxLayout, QMenu, QTabBar, QToolButton, QWidget


def icon(name: str):
    return QgsApplication.getThemeIcon(f"/{name}")


PLUGIN_ICON = os.path.join(os.path.dirname(os.path.dirname(__file__)), "icon.svg")
TOOL_ICON = os.path.join(os.path.dirname(__file__), "export_tool.svg")
FULL_SCREEN_ICON = os.path.join(os.path.dirname(__file__), "full_screen.svg")
EXIT_FULL_SCREEN_ICON = os.path.join(os.path.dirname(__file__), "exit_full_screen.svg")


def plugin_icon() -> QIcon:
    """The QNodes icon (icon.svg; icon.png is the same at 64 px, for the Plugin Manager)."""
    return QIcon(PLUGIN_ICON)


def tool_icon() -> QIcon:
    """Export graph as Processing tool: nodes feeding a gear."""
    return QIcon(TOOL_ICON)


def full_screen_icon(on: bool = False) -> QIcon:
    """Full screen (corners out); `on`: leave full screen (corners in)."""
    return QIcon(EXIT_FULL_SCREEN_ICON if on else FULL_SCREEN_ICON)


class GraphBar(QWidget):
    currentChanged = pyqtSignal(int)  # noqa: N815
    tabMoved = pyqtSignal(int, int)  # noqa: N815
    newRequested = pyqtSignal()  # noqa: N815
    renameRequested = pyqtSignal(int)  # noqa: N815
    duplicateRequested = pyqtSignal(int)  # noqa: N815
    deleteRequested = pyqtSignal(int)  # noqa: N815
    importRequested = pyqtSignal()  # noqa: N815
    exportRequested = pyqtSignal(int)  # noqa: N815
    toolRequested = pyqtSignal(int)  # noqa: N815

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("QNodesGraphBar")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 0)
        layout.setSpacing(2)

        self.tabs = QTabBar()
        self.tabs.setObjectName("QNodesGraphTabs")
        self.tabs.setMovable(True)
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setDocumentMode(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self._tab_menu)
        self.tabs.tabBarDoubleClicked.connect(self._double_clicked)
        self.tabs.currentChanged.connect(self.currentChanged)
        self.tabs.tabMoved.connect(self.tabMoved)
        layout.addWidget(self.tabs, 0, Qt.AlignmentFlag.AlignBottom)

        self.add_btn = QToolButton()
        self.add_btn.setObjectName("QNodesTabAdd")
        self.add_btn.setText("+")
        self.add_btn.setToolTip("New graph")
        self.add_btn.setAutoRaise(True)
        self.add_btn.clicked.connect(self.newRequested)
        layout.addWidget(self.add_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)

        self.menu_btn = QToolButton()
        self.menu_btn.setObjectName("QNodesGraphMenu")
        self.menu_btn.setText("Graphs")
        self.menu_btn.setIcon(icon("processingModel.svg"))
        self.menu_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_btn.setAutoRaise(True)
        main, self._main_actions = self._build_menu(None)
        self.menu_btn.setMenu(main)
        self.menu_btn.menu().aboutToShow.connect(self._refresh_main_menu)
        layout.addWidget(self.menu_btn, 0, Qt.AlignmentFlag.AlignVCenter)

    # ---- tabs -----------------------------------------------------------------------

    def add_tab(self, name: str) -> int:
        index = self.tabs.addTab(name)
        self.tabs.setTabToolTip(index, f"{name}\nDouble-click to rename · right-click for more")
        return index

    def set_tab_name(self, index: int, name: str) -> None:
        self.tabs.setTabText(index, name)
        self.tabs.setTabToolTip(index, f"{name}\nDouble-click to rename · right-click for more")

    def current(self) -> int:
        return self.tabs.currentIndex()

    def count(self) -> int:
        return self.tabs.count()

    # ---- menus ----------------------------------------------------------------------

    def _build_menu(self, index: int | None) -> tuple[QMenu, list]:
        """index None: the main menu (acts on the current graph)."""
        menu = QMenu(self)

        def which() -> int:
            return self.current() if index is None else index

        menu.addAction(icon("mActionAdd.svg"), "New graph", self.newRequested.emit)
        menu.addAction(icon("mActionFileOpen.svg"), "Import graph…", self.importRequested.emit)
        menu.addSeparator()
        rename = menu.addAction("Rename…", lambda: self.renameRequested.emit(which()))
        dup = menu.addAction(
            icon("mActionEditCopy.svg"), "Duplicate", lambda: self.duplicateRequested.emit(which())
        )
        export = menu.addAction(
            icon("mActionFileSaveAs.svg"), "Export graph…", lambda: self.exportRequested.emit(which())
        )
        tool = menu.addAction(
            tool_icon(), "Export as Processing tool…", lambda: self.toolRequested.emit(which())
        )
        menu.addSeparator()
        delete = menu.addAction(
            icon("mActionDeleteSelected.svg"), "Delete", lambda: self.deleteRequested.emit(which())
        )
        return menu, [rename, dup, export, tool, delete]

    def _refresh_main_menu(self) -> None:
        has = self.count() > 0
        for action in self._main_actions:
            action.setEnabled(has)

    def _tab_menu(self, pos) -> None:
        index = self.tabs.tabAt(pos)
        if index < 0:
            menu = QMenu(self)
            menu.addAction(icon("mActionAdd.svg"), "New graph", self.newRequested.emit)
            menu.addAction(icon("mActionFileOpen.svg"), "Import graph…", self.importRequested.emit)
        else:
            menu, _ = self._build_menu(index)
        menu.exec(self.tabs.mapToGlobal(pos))
        menu.deleteLater()

    def _double_clicked(self, index: int) -> None:
        if index >= 0:
            self.renameRequested.emit(index)
        else:
            self.newRequested.emit()
