"""QGIS plugin entry: menu action and dock."""

from __future__ import annotations

from qgis.core import QgsApplication, QgsProject
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QAction

MENU = "&QNodes"


class QNodesPlugin:
    def __init__(self, iface) -> None:
        self.iface = iface
        self.action: QAction | None = None
        self.dock = None
        self.registry = None

    def initGui(self) -> None:  # noqa: N802 (QGIS API)
        self.action = QAction(
            QgsApplication.getThemeIcon("/processingModel.svg"), "QNodes Editor", self.iface.mainWindow()
        )
        self.action.setCheckable(True)
        self.action.triggered.connect(self.toggle_dock)
        self.iface.addPluginToMenu(MENU, self.action)
        self.iface.addToolBarIcon(self.action)

    def unload(self) -> None:
        if self.dock is not None:
            self.dock.shutdown()
            project = QgsProject.instance()
            project.writeProject.disconnect(self.dock.write_to_project)
            project.readProject.disconnect(self.dock.read_from_project)
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        if self.action is not None:
            self.iface.removePluginMenu(MENU, self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action = None

    def _ensure_dock(self) -> None:
        if self.dock is not None:
            return
        # Imported here so QGIS starts fast and Processing is fully loaded first.
        from .qgis_nodes import build_registry
        from .ui.dock import QNodesDock

        self.registry = build_registry()
        self.dock = QNodesDock(self.iface, self.registry, self.iface.mainWindow())
        self.iface.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.dock)
        self.dock.visibilityChanged.connect(self.action.setChecked)
        project = QgsProject.instance()
        project.writeProject.connect(self.dock.write_to_project)
        project.readProject.connect(self.dock.read_from_project)
        self.dock.read_from_project()

    def toggle_dock(self, checked: bool) -> None:
        self._ensure_dock()
        self.dock.setVisible(checked)
