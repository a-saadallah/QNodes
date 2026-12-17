"""QNodes plugin class: menu entry, toolbar button and the editor dock.

Based on the Plugin Builder template (http://g-sherman.github.io/Qgis-Plugin-Builder/).
"""

from __future__ import annotations

import os

from qgis.core import QgsApplication, QgsProject, QgsSettings
from qgis.PyQt.QtCore import QCoreApplication, QLocale, Qt, QTranslator
from qgis.PyQt.QtWidgets import QAction

MENU = "&QNodes"


class QNodes:
    """QGIS plugin implementation."""

    def __init__(self, iface) -> None:
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.action: QAction | None = None
        self.dock = None
        self.registry = None
        self.translator = None
        self.help_action = None
        self.settings_action = None

        locale = (QgsSettings().value("locale/userLocale", QLocale().name()) or "")[0:2]
        locale_path = os.path.join(self.plugin_dir, "i18n", f"{locale}.qm")
        if os.path.exists(locale_path):
            self.translator = QTranslator()
            self.translator.load(locale_path)
            QCoreApplication.installTranslator(self.translator)

    def tr(self, message: str) -> str:
        return QCoreApplication.translate("QNodes", message)

    def initGui(self) -> None:  # noqa: N802 (QGIS API)
        from .ui.graphbar import plugin_icon

        self.action = QAction(
            plugin_icon(),
            self.tr("QNodes Editor"),
            self.iface.mainWindow(),
        )
        self.action.setCheckable(True)
        self.action.triggered.connect(self.toggle_dock)
        self.iface.addPluginToMenu(MENU, self.action)
        self.iface.addToolBarIcon(self.action)
        self.help_action = QAction(
            QgsApplication.getThemeIcon("/mActionHelpContents.svg"),
            self.tr("QNodes Help"),
            self.iface.mainWindow(),
        )
        self.help_action.triggered.connect(self.show_help)
        self.iface.addPluginToMenu(MENU, self.help_action)
        self.settings_action = QAction(
            QgsApplication.getThemeIcon("/mActionOptions.svg"),
            self.tr("QNodes Settings…"),
            self.iface.mainWindow(),
        )
        self.settings_action.triggered.connect(self.show_settings)
        self.iface.addPluginToMenu(MENU, self.settings_action)

    def unload(self) -> None:
        if self.dock is not None:
            self.dock.shutdown()
            project = QgsProject.instance()
            project.writeProject.disconnect(self.dock.write_to_project)
            project.readProject.disconnect(self.dock.read_from_project)
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        if self.settings_action is not None:
            self.iface.removePluginMenu(MENU, self.settings_action)
            self.settings_action = None
        if self.help_action is not None:
            self.iface.removePluginMenu(MENU, self.help_action)
            self.help_action = None
        if self.action is not None:
            self.iface.removePluginMenu(MENU, self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action = None
        if self.translator is not None:
            QCoreApplication.removeTranslator(self.translator)
            self.translator = None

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

    def show_settings(self) -> None:
        self._ensure_dock()
        self.dock.open_settings()

    def show_help(self) -> None:
        from .ui.help import open_help

        open_help()

    def toggle_dock(self, checked: bool) -> None:
        self._ensure_dock()
        self.dock.setVisible(checked)
