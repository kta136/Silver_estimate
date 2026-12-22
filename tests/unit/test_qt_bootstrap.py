from __future__ import annotations

import os
import subprocess
import sys

import pytest

from silverestimate.infrastructure import qt_bootstrap


@pytest.mark.parametrize(
    "platform, configured, expected",
    [
        pytest.param("win32", None, "windows:darkmode=0", id="sets-default-when-unset"),
        pytest.param(
            "linux", "windows:darkmode=2", "windows:darkmode=2", id="noop-off-windows"
        ),
        pytest.param("win32", "offscreen", "offscreen", id="keeps-offscreen"),
        pytest.param(
            "win32",
            "windows:fontengine=freetype,darkmode=2",
            "windows:fontengine=freetype,darkmode=0",
            id="replaces-existing-darkmode",
        ),
        pytest.param(
            "win32",
            "windows:fontengine=freetype,menus=native,darkmode=1",
            "windows:fontengine=freetype,menus=native,darkmode=0",
            id="keeps-other-options",
        ),
    ],
)
def test_disable_windows_dark_mode(monkeypatch, platform, configured, expected) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv(qt_bootstrap.QT_QPA_PLATFORM, configured or "")

    qt_bootstrap.disable_windows_dark_mode()

    assert os.environ[qt_bootstrap.QT_QPA_PLATFORM] == expected


def test_qt_is_configured_before_the_application_exists() -> None:
    """These choices only count before QApplication, so they need a fresh process."""
    script = """
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QGuiApplication
from silverestimate.infrastructure.qt_bootstrap import configure_qt_before_application

configure_qt_before_application()
assert QCoreApplication.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
assert (
    QGuiApplication.highDpiScaleFactorRoundingPolicy()
    is Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
)
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
