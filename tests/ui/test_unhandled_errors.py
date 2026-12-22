"""An error in a button or a background thread is logged and shown, once."""

import logging
import sys
import threading

import pytest
from PySide6.QtWidgets import QMessageBox, QPushButton

from silverestimate.infrastructure import unhandled_errors
from silverestimate.infrastructure.unhandled_errors import UnhandledErrorReporter

LOGGER = logging.getLogger("test.unhandled")


@pytest.fixture
def shown(qtbot, monkeypatch):
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: messages.append(args[2]))
    # pytest-qt replaces the hook to fail tests on such errors; put it back after.
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    reporter = UnhandledErrorReporter(LOGGER)
    reporter.install()
    yield messages
    reporter.uninstall()


def _fail():
    raise ValueError("bad value")


@pytest.mark.parametrize("where", ["button", "thread"])
def test_an_unhandled_error_is_logged_and_shown(qtbot, shown, caplog, where):
    caplog.set_level(logging.ERROR, logger=LOGGER.name)
    if where == "button":
        button = QPushButton()
        qtbot.addWidget(button)
        button.clicked.connect(_fail)
        button.click()
    else:
        worker = threading.Thread(target=_fail)
        worker.start()
        worker.join()
    qtbot.waitUntil(lambda: bool(shown), timeout=2000)
    assert "Details: ValueError: bad value" in shown[0]
    assert "in _fail" in caplog.text


def test_a_repeating_error_is_reported_again_only_after_a_pause(
    qtbot, shown, caplog, monkeypatch
):
    now = [100.0]
    monkeypatch.setattr(unhandled_errors.time, "monotonic", lambda: now[0])
    button = QPushButton()
    qtbot.addWidget(button)
    button.clicked.connect(_fail)
    for _ in range(5):
        button.click()
    qtbot.waitUntil(lambda: bool(shown), timeout=2000)
    qtbot.wait(20)
    assert len(shown) == 1
    now[0] += unhandled_errors.QUIET_SECONDS
    button.click()
    qtbot.waitUntil(lambda: len(shown) == 2, timeout=2000)


def test_a_stop_request_is_left_to_python(shown, monkeypatch):
    passed_on = []
    reporter = UnhandledErrorReporter(LOGGER)
    monkeypatch.setattr(reporter, "_previous_hook", lambda *args: passed_on.append(1))
    reporter.report(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert passed_on == [1]
