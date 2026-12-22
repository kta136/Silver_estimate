"""Qt bootstrap helpers that must run before creating QApplication."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication

QT_QPA_PLATFORM = "QT_QPA_PLATFORM"
WINDOWS_QPA_PLATFORM = "windows"
WINDOWS_LIGHT_MODE_QPA_PLATFORM = "windows:darkmode=0"


def windows_platform_without_dark_mode(platform: str) -> str:
    """Return a Windows QPA platform string with Qt dark mode disabled."""
    plugin, separator, options = platform.partition(":")
    if plugin.lower() != WINDOWS_QPA_PLATFORM:
        return platform

    option_parts = [
        option
        for raw_option in options.split(",")
        if (option := raw_option.strip()) and not option.lower().startswith("darkmode=")
    ]
    option_parts.append("darkmode=0")
    return f"{plugin}{separator or ':'}{','.join(option_parts)}"


def disable_windows_dark_mode() -> None:
    """Disable Qt's Windows dark-mode integration without changing other plugins."""
    if sys.platform != "win32":
        return

    configured_platform = os.environ.get(QT_QPA_PLATFORM)
    os.environ[QT_QPA_PLATFORM] = (
        windows_platform_without_dark_mode(configured_platform)
        if configured_platform
        else WINDOWS_LIGHT_MODE_QPA_PLATFORM
    )


def configure_qt_before_application() -> None:
    """Choose light mode, exact display scaling and Qt's own dialogs."""
    disable_windows_dark_mode()
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    QGuiApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
