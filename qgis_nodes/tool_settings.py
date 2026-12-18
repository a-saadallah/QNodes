"""Where external tools are installed: local QGIS settings under `qnodes/tools/NAME`.

Node packs read them as `{config.NAME}`. They are never stored in graph files.
"""

from __future__ import annotations

from qgis.core import QgsSettings

SETTINGS_TOOLS = "qnodes/tools"


def tool_config() -> dict[str, str]:
    """Every saved tool setting (empty values are left out: they mean "not set")."""
    s = QgsSettings()
    s.beginGroup(SETTINGS_TOOLS)
    try:
        values = {k: s.value(k, "") for k in s.childKeys()}
    finally:
        s.endGroup()
    return {k: str(v) for k, v in values.items() if v not in (None, "")}


def save_tool_config(values: dict[str, str]) -> None:
    """Save the given settings; an empty value removes the setting."""
    s = QgsSettings()
    for name, value in values.items():
        value = (value or "").strip()
        key = f"{SETTINGS_TOOLS}/{name}"
        if value:
            s.setValue(key, value)
        else:
            s.remove(key)


def tools_dir() -> str:
    """<QGIS profile>/qnodes/tools: where Download and set up puts external tools."""
    import os

    from qgis.core import QgsApplication

    return os.path.join(QgsApplication.qgisSettingsDirPath(), "qnodes", "tools")
