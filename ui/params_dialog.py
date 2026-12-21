"""A node's parameter panel: QGIS's own Processing widgets for every parameter.

The panel is the one the Processing toolbox dialog uses, so every parameter
type works exactly as in QGIS, including field mapping, aggregates, matrices,
data-defined (ƒ) values, the raster calculator and plugin-specific widgets.

Layers connected to the node are shown as such (read-only): the panel gets a
preview of the upstream result (fields, bands, sample features), so field
lists and expression builders show what will actually arrive.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qgis.core import QgsApplication, QgsProject
from qgis.gui import QgsMessageBar
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QVBoxLayout,
)

from ..core.sockets import SocketType
from ..qgis_nodes import qvalues

if TYPE_CHECKING:
    from .items import NodeItem
    from .scene import GraphScene

T = SocketType
LAYER_SOCKETS = {T.VECTOR, T.RASTER, T.POINTCLOUD, T.MESH}


class _AnswerYes:
    """Answers "Yes" to message boxes QGIS widgets open while values are loaded."""

    def __enter__(self):
        self.timer = QTimer()
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._answer)
        self.timer.start()
        return self

    def __exit__(self, *exc) -> None:
        self.timer.stop()

    @staticmethod
    def _answer() -> None:
        box = QApplication.activeModalWidget()
        if isinstance(box, QMessageBox):
            yes = box.button(QMessageBox.StandardButton.Yes)
            if yes is not None:
                yes.click()
            else:
                box.accept()


# Algorithms shown in an open dialog. QGIS's panel keeps a plain pointer to its
# algorithm, so the Python object must outlive the panel: it is released only
# after the dialog (and the panel in it) has been destroyed.
_ALIVE: set = set()


def _keep_until_destroyed(dialog: QDialog, alg) -> None:
    _ALIVE.add(alg)
    dialog.destroyed.connect(lambda *_: QTimer.singleShot(0, lambda: _ALIVE.discard(alg)))


def _panel_class():
    try:
        from processing.gui.ParametersPanel import ParametersPanel  # QGIS 3 (needs Processing loaded)
    except ImportError:  # QGIS 4: the panel is QGIS's C++ widget
        return _panel_class_qgis4()

    from ..qgis_nodes.processing_nodes import _has_flag

    class InputsPanel(ParametersPanel):
        """QGIS's parameter panel, reporting input values only.

        Nodes keep results in memory, so output-file widgets are never read. (Reading
        them from QNodes' dialog can block inside QGIS; the panel reads all values on
        every change to recompute dependent defaults.)
        """

        def createProcessingParameters(self, flags=None):  # noqa: N802 (QGIS API)
            parameters = dict(getattr(self, "extra_parameters", {}))
            for param in self.algorithm().parameterDefinitions():
                if param.isDestination() or _has_flag(param, "Hidden"):
                    continue
                wrapper = self.wrappers.get(param.name())
                if wrapper is not None:
                    parameters[param.name()] = wrapper.parameterValue()
            return self.algorithm().preprocessParameters(parameters)

    return InputsPanel


def _panel_class_qgis4():
    """QGIS 4 (4.4+): QgsProcessingParametersWidget, with the few names the dialog uses
    (``wrappers`` as a dict by parameter name, ``processing_context``)."""
    from qgis.core import QgsProcessingContext
    from qgis.gui import QgsProcessingContextGenerator, QgsProcessingParametersWidget

    from ..qgis_nodes.processing_nodes import _has_flag

    class ContextGenerator(QgsProcessingContextGenerator):
        def __init__(self, context):
            super().__init__()
            self.context = context

        def processingContext(self):  # noqa: N802 (QGIS API)
            return self.context

    class InputsPanel(QgsProcessingParametersWidget):
        """QGIS's parameter panel, reporting input values only (see the QGIS 3 class)."""

        def __init__(self, parent, alg):
            super().__init__(
                alg, False, None, getattr(parent, "bar", None), parent
            )  # (alg, in place, layer, bar, parent)
            self.processing_context = QgsProcessingContext()
            self.processing_context.setProject(QgsProject.instance())
            self.processing_context.setTransformContext(QgsProject.instance().transformContext())
            self._generator = ContextGenerator(self.processing_context)  # must outlive the panel's use
            self.registerProcessingContextGenerator(self._generator)
            self.wrappers = {}  # QGIS calls createProcessingParameters while it builds the widgets
            self.initWidgets()
            self.wrappers = {
                w.parameterDefinition().name(): w for w in QgsProcessingParametersWidget.wrappers(self)
            }

        def createProcessingParameters(self, flags=None):  # noqa: N802 (QGIS API)
            # Called from C++: an exception here would crash QGIS, so never raise.
            parameters = {}
            wrappers = getattr(self, "wrappers", None) or {
                w.parameterDefinition().name(): w for w in QgsProcessingParametersWidget.wrappers(self)
            }
            for param in self.algorithm().parameterDefinitions():
                if param.isDestination() or _has_flag(param, "Hidden"):
                    continue
                wrapper = wrappers.get(param.name())
                if wrapper is not None:
                    parameters[param.name()] = wrapper.parameterValue()
            return self.algorithm().preprocessParameters(parameters)

    return InputsPanel


def _is_layer_param(sdef) -> bool:
    return sdef.type in LAYER_SOCKETS or sdef.meta.get("processing_type") in ("layer", "multilayer")


class ParametersDialog(QDialog):
    def __init__(self, scene: GraphScene, item: NodeItem, focus: str | None = None, parent=None) -> None:
        super().__init__(parent)

        self.scene = scene
        self.item = item
        self.node = item.node
        self.node_type = item.node_type
        alg = QgsApplication.processingRegistry().createAlgorithmById(self.node.type_id)
        if alg is None:
            raise ValueError(f"'{self.node.type_id}' is not a Processing algorithm")
        self.setWindowTitle(f"{self.node.label or self.node_type.label} — parameters")
        self.resize(560, 640)

        self.alg = alg
        _keep_until_destroyed(self, alg)  # the panel only holds a pointer to it
        self.bar = QgsMessageBar(self)
        self.panel = _panel_class()(self, alg)
        self._linked: set[str] = set()
        self._fixed: set[str] = set()  # shown, not editable here
        self._fill()
        # QGIS 4.4's field mapping widgets crash when the project is cleared while they
        # exist: drop the panel first if that happens before this dialog is deleted.
        # (QGIS 3.28 has no aboutToBeCleared signal; that crash is a QGIS 4 one.)
        about_to_clear = getattr(QgsProject.instance(), "aboutToBeCleared", None)
        if about_to_clear is not None:
            about_to_clear.connect(self._drop_panel)

        layout = QVBoxLayout(self)
        intro = QLabel(alg.shortHelpString() or alg.shortDescription() or "")
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        intro.setMaximumHeight(90)
        if intro.text():
            layout.addWidget(intro)
        layout.addWidget(self.bar)
        layout.addWidget(self.panel, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if focus and focus in self.panel.wrappers:
            w = self._widget(self.panel.wrappers[focus])
            if w is not None:
                w.setFocus()

    def messageBar(self) -> QgsMessageBar:  # noqa: N802 (used by Processing widgets)
        return self.bar

    @staticmethod
    def _widget(wrapper):
        w = getattr(wrapper, "widget", None)
        if w is None or callable(w):
            w = wrapper.wrappedWidget()
        return w

    def _fill(self) -> None:
        store = self.panel.processing_context.temporaryLayerStore()
        project = QgsProject.instance()
        values = {}
        for sdef in self.node_type.inputs:
            name = sdef.name
            if name not in self.panel.wrappers:
                continue
            links = self.scene.graph.links_into(self.node.id, name)
            if links:
                self._linked.add(name)
                if _is_layer_param(sdef):
                    ids = []
                    for layer in self.scene.upstream_layers(self.node.id, name):
                        if project.mapLayer(layer.id()) is not layer:
                            store.addMapLayer(layer)  # the store owns preview copies
                        ids.append(layer.id())
                    if ids:
                        values[name] = ids if sdef.multi else ids[0]
                else:
                    value = self.node.values.get(name, sdef.default)
                    if value is not None:
                        values[name] = qvalues.decode(value)
                continue
            if _is_layer_param(sdef):
                self._fixed.add(name)  # layers come in through links (sampling applies there)
                continue
            value = self.node.values.get(name, sdef.default)
            if value is not None:
                values[name] = qvalues.decode(value)
        # Widgets that depend on a layer (field mapping, aggregates) were filled from the
        # first project layer when the panel was built; switching to the connected layer
        # makes QGIS ask whether to reload them. Yes: they must follow the connected layer
        # (stored values are applied right after, in parameter order).
        with _AnswerYes():
            self.panel.setParameters(values)

        for name, wrapper in self.panel.wrappers.items():
            param = wrapper.parameterDefinition()
            widget = self._widget(wrapper)
            if param.isDestination():
                # Results stay in memory; the Export node writes files. (Hiding these
                # widgets is not an option: QGIS's output widget hangs when hidden.)
                if widget is not None:
                    widget.setEnabled(False)
                    widget.setToolTip("QNodes keeps results in memory. Use an Export node to save files.")
                continue
            if widget is None:
                continue
            if name in self._linked:
                widget.setEnabled(False)
                widget.setToolTip("Connected in the node editor")
            elif name in self._fixed:
                widget.setEnabled(False)
                widget.setToolTip("Connect a layer to this input in the node editor")

    def values(self) -> dict:
        """The edited values, stored form, for inputs that are not connected."""
        out, errors = {}, []
        for sdef in self.node_type.inputs:
            name = sdef.name
            if name in self._linked or name in self._fixed or name not in self.panel.wrappers:
                continue
            try:
                out[name] = qvalues.encode(self.panel.wrappers[name].parameterValue())
            except TypeError as exc:
                errors.append(f"{sdef.display_name}: {exc}")
        if errors:
            self.scene.show_message("; ".join(errors))
        return out

    def accept(self) -> None:
        self.scene.set_values(self.node.id, self.values(), f"Edit {self.node_type.label}")
        super().accept()

    def done(self, result) -> None:
        """Closed (OK or Cancel): the values are read, so the panel goes now. A closed
        dialog that is not deleted yet must not react to layer changes: QGIS's panel
        then asks for a processing context it no longer has (crash in QGIS 4.5)."""
        super().done(result)
        self._drop_panel()

    def _drop_panel(self) -> None:
        panel = getattr(self, "panel", None)
        if panel is not None and not sip.isdeleted(panel):
            sip.delete(panel)
