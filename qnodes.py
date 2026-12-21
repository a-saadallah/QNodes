"""QNodes plugin class: menu entry, toolbar button and the editor dock.

Based on the Plugin Builder template (http://g-sherman.github.io/Qgis-Plugin-Builder/).
"""

from __future__ import annotations

import os

from qgis.core import QgsApplication, QgsProject, QgsSettings
from qgis.PyQt.QtCore import QCoreApplication, QLocale, Qt, QTranslator

try:  # Qt6 (QGIS 4) has QAction in QtGui; QGIS's QtWidgets shim may drop it one day
    from qgis.PyQt.QtGui import QAction
except ImportError:  # Qt5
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
        self.support_action = None
        self.provider = None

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
        from .core import support

        if support.enabled():
            self.support_action = QAction("\u2665 " + self.tr("Support QNodes…"), self.iface.mainWindow())
            self.support_action.triggered.connect(self.show_support)
            self.iface.addPluginToMenu(MENU, self.support_action)
        self._add_provider()

    def _add_provider(self) -> None:
        """Node groups of the group library as tools in Processing Toolbox › QNodes."""
        from .core import grouplib
        from .qgis_nodes import group_library
        from .qgis_nodes.processing_provider import QNodesProvider

        group_library.configure()
        self.provider = QNodesProvider(self.get_registry)
        if QgsApplication.processingRegistry().addProvider(self.provider):
            grouplib.add_listener(self.provider.refreshAlgorithms)
        else:
            self.provider = None

    def get_registry(self):
        """The node types, built on first use (main thread; Processing must be loaded)."""
        if self.registry is None:
            from .qgis_nodes import build_registry

            self.registry = build_registry()
        return self.registry

    def unload(self) -> None:
        if self.provider is not None:
            from .core import grouplib

            grouplib.remove_listener(self.provider.refreshAlgorithms)
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None
        if self.dock is not None:
            self.dock.shutdown()
            project = QgsProject.instance()
            project.writeProject.disconnect(self.dock.write_to_project)
            project.readProject.disconnect(self.dock.read_from_project)
            project.cleared.disconnect(self.dock.project_cleared)
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        if self.support_action is not None:
            self.iface.removePluginMenu(MENU, self.support_action)
            self.support_action = None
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
        from .ui.dock import QNodesDock

        self.dock = QNodesDock(self.iface, self.get_registry(), self.iface.mainWindow())
        self.iface.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.dock)
        self.dock.visibilityChanged.connect(self.action.setChecked)
        project = QgsProject.instance()
        project.writeProject.connect(self.dock.write_to_project)
        project.readProject.connect(self.dock.read_from_project)
        project.cleared.connect(self.dock.project_cleared)
        self.dock.read_from_project()

    def show_settings(self) -> None:
        self._ensure_dock()
        self.dock.open_settings()

    def show_help(self) -> None:
        from .ui.help import open_help

        open_help()

    def show_support(self) -> None:
        from .ui.support_dialog import SupportDialog

        SupportDialog(self.iface.mainWindow()).exec()

    def toggle_dock(self, checked: bool) -> None:
        self._ensure_dock()
        self.dock.setVisible(checked)
