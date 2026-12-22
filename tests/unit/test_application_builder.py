from __future__ import annotations

import logging
from importlib.util import find_spec

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMainWindow

from silverestimate.controllers import startup_controller
from silverestimate.controllers.startup_controller import StartupResult, StartupStatus
from silverestimate.infrastructure import application as application_module
from silverestimate.infrastructure.application import (
    MODULES_NEEDED_AFTER_SIGN_IN,
    ApplicationBuilder,
    ApplicationContext,
)
from silverestimate.infrastructure.logger import DEFAULT_BACKUP_DAYS
from silverestimate.persistence.database_manager import DatabaseManager


class _StartUp:
    """What the real start-up did, and what sign-in should answer."""

    def __init__(self) -> None:
        self.result = StartupResult(status=StartupStatus.CANCELLED)
        self.log_config = {
            "debug_mode": False,
            "enable_info": True,
            "enable_error": True,
            "enable_debug": False,
            "cleanup_days": 7,
            "auto_cleanup": False,
        }
        self.log_setups: list[dict] = []
        self.configured = 0
        self.messages: list[tuple[str, str]] = []


@pytest.fixture
def start_up(tmp_path, monkeypatch, qt_application_state):
    """Run the builder on the real QApplication, away from this PC's own data."""
    state = _StartUp()
    state.log_config["log_dir"] = str(tmp_path / "logs")

    def setup_logging(**kwargs):
        state.log_setups.append(kwargs)
        return logging.getLogger("test.application_builder")

    def configure_qt():
        state.configured += 1

    monkeypatch.setattr(application_module, "DB_PATH", str(tmp_path / "shop.db"))
    monkeypatch.setattr(application_module, "get_log_config", lambda: state.log_config)
    monkeypatch.setattr(application_module, "setup_logging", setup_logging)
    # These act on the whole process, which the test run shares.
    monkeypatch.setattr(application_module, "qInstallMessageHandler", lambda _: None)
    monkeypatch.setattr(application_module, "set_app_user_model_id", lambda _: None)
    monkeypatch.setattr(
        application_module.qt_bootstrap, "configure_qt_before_application", configure_qt
    )
    monkeypatch.setattr(
        application_module.QMessageBox,
        "critical",
        lambda _parent, title, message: state.messages.append((title, message)),
    )
    monkeypatch.setattr(
        startup_controller.StartupController,
        "authenticate_and_prepare",
        lambda _self: state.result,
    )

    def no_window(*_args, **_kwargs):
        raise AssertionError("No window may open.")

    monkeypatch.setattr("silverestimate.ui.main_window.MainWindow", no_window)
    monkeypatch.setattr(application_module, "import_module", lambda _name: None)
    return state


@pytest.fixture
def database(tmp_path):
    manager = DatabaseManager(
        str(tmp_path / "shop.db"), "test-password", device_secret=b"D" * 32
    )
    yield manager
    manager.close()


@pytest.mark.parametrize(
    "startup_result, expected_exit_code",
    [
        pytest.param(StartupResult(status=StartupStatus.CANCELLED), 0, id="cancelled"),
        pytest.param(StartupResult(status=StartupStatus.WIPED), 0, id="data-wiped"),
        pytest.param(
            StartupResult(status=StartupStatus.FAILED), 1, id="sign-in-failed"
        ),
        pytest.param(
            StartupResult(status=StartupStatus.OK, db=None), 1, id="no-database"
        ),
    ],
)
def test_run_exits_without_a_window_when_sign_in_does_not_finish(
    start_up, startup_result, expected_exit_code
):
    start_up.result = startup_result

    assert ApplicationBuilder().run() == expected_exit_code
    assert start_up.messages == []


@pytest.mark.parametrize(
    ("auto_cleanup", "backup_days", "cleanups"),
    [(True, 7, [7]), (False, DEFAULT_BACKUP_DAYS, [])],
)
def test_log_retention_follows_the_automatic_cleanup_setting(
    start_up, monkeypatch, auto_cleanup, backup_days, cleanups
):
    cleaned = []
    monkeypatch.setattr(
        application_module, "cleanup_old_logs", lambda _dir, days: cleaned.append(days)
    )
    start_up.log_config["auto_cleanup"] = auto_cleanup

    ApplicationBuilder().run()

    assert [setup["backup_days"] for setup in start_up.log_setups] == [backup_days]
    assert cleaned == cleanups


def test_run_shows_the_window_runs_the_event_loop_and_closes_the_database(
    start_up, qt_app, database, monkeypatch
):
    start_up.result = StartupResult(status=StartupStatus.OK, db=database)
    seen = []

    def main_window(db_manager, logger, *, defer_runtime):
        assert db_manager is database
        assert logger is logging.getLogger("test.application_builder")
        assert defer_runtime is True
        window = QMainWindow()

        def finish():
            seen.append((window.isVisible(), database.conn is not None))
            qt_app.exit(42)

        QTimer.singleShot(0, finish)
        return window

    monkeypatch.setattr("silverestimate.ui.main_window.MainWindow", main_window)

    assert ApplicationBuilder().run() == 42

    assert seen == [(True, True)]
    assert database.conn is None
    assert start_up.configured == 1
    assert "QMenuBar" in qt_app.styleSheet()
    assert not qt_app.windowIcon().isNull()
    assert start_up.messages == []


def test_startup_preloader_runs_in_the_background(qtbot, monkeypatch):
    imported = []
    context = ApplicationContext()
    monkeypatch.setattr(application_module, "import_module", imported.append)

    ApplicationBuilder()._schedule_startup_preload(context)

    # It waits for the event loop, so it never delays the sign-in window.
    assert context.startup_preload_thread is None
    qtbot.waitUntil(
        lambda: imported == list(MODULES_NEEDED_AFTER_SIGN_IN), timeout=2000
    )
    context.startup_preload_thread.join(timeout=2)


@pytest.mark.parametrize("module", MODULES_NEEDED_AFTER_SIGN_IN)
def test_every_preloaded_module_exists(module):
    # A wrong name here fails quietly and only makes the first window slower.
    assert find_spec(module) is not None


def test_a_window_that_cannot_start_is_reported_and_closes_the_database(
    start_up, database, monkeypatch
):
    start_up.result = StartupResult(status=StartupStatus.OK, db=database)

    def main_window(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("silverestimate.ui.main_window.MainWindow", main_window)

    assert ApplicationBuilder().run() == 1

    assert database.conn is None
    [(title, message)] = start_up.messages
    assert title == "Fatal Error"
    assert message.endswith("Error: boom")
