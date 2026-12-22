"""Exercise the real nested event loop, worker lifetime and backup feedback."""

import threading
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QPushButton

from silverestimate.infrastructure.settings import SettingsKey, get_app_settings
from silverestimate.persistence.database_manager import (
    MaintenanceOutcome,
    MaintenanceStatus,
)
from silverestimate.ui.maintenance_progress import MaintenanceProgressDialog
from silverestimate.ui.settings_data_page import (
    DataManagementPage,
    SettingsDataController,
    format_backup_time,
)


def test_progress_keeps_ui_responsive_and_cannot_close_early(qtbot):
    release = threading.Event()
    started = threading.Event()
    worker_ids = []
    ticks = []
    owner = threading.get_ident()

    def work():
        worker_ids.append(threading.get_ident())
        started.set()
        assert release.wait(5)
        return "completed"

    dialog = MaintenanceProgressDialog(work, "Test")
    qtbot.addWidget(dialog)
    timer = QTimer(dialog)

    def heartbeat():
        if started.is_set():
            ticks.append(1)
            dialog.reject()
            dialog.close()
            assert dialog.isVisible()
            if len(ticks) >= 3:
                release.set()

    timer.timeout.connect(heartbeat)
    timer.start(10)
    try:
        assert dialog.run_operation() == "completed"
    finally:
        release.set()
        timer.stop()
    assert len(ticks) >= 3
    assert worker_ids[0] != owner
    assert not dialog._worker.isRunning()


def test_worker_error_returns_only_after_thread_stops(qtbot):
    def fail():
        raise OSError("disk failure")

    dialog = MaintenanceProgressDialog(fail, "Test")
    qtbot.addWidget(dialog)
    with pytest.raises(OSError, match="disk failure"):
        dialog.run_operation()
    assert not dialog._worker.isRunning()


class _Commands:
    """Records which of the main window's commands a button asked for."""

    def __init__(self):
        self.asked = []

    def __getattr__(self, name):
        return lambda *_args: self.asked.append(name)


@pytest.mark.parametrize(
    "button,command",
    [
        ("Back Up Item Catalog...", "create_item_catalog_backup"),
        ("Restore Item Catalog...", "restore_item_catalog"),
        ("Delete Vouchers by Range...", "delete_vouchers_by_range"),
        ("Delete All Estimates...", "delete_all_estimates"),
        ("Delete All Data...", "delete_all_data"),
    ],
)
def test_each_button_runs_its_own_command(qtbot, settings_stub, button, command):
    del settings_stub
    commands = _Commands()
    page = DataManagementPage(
        SettingsDataController(lambda: None), commands, lambda: None
    )
    qtbot.addWidget(page)
    (found,) = [b for b in page.findChildren(QPushButton) if b.text() == button]
    found.click()
    assert commands.asked == [command]


def make_page(qtbot, database, close_after_restore=lambda: None):
    owner = threading.get_ident()

    def provider():
        assert threading.get_ident() == owner
        return database

    page = DataManagementPage(
        SettingsDataController(provider), _Commands(), close_after_restore
    )
    qtbot.addWidget(page)
    return page


@pytest.mark.parametrize("succeeded", [True, False])
def test_backup_timestamp_changes_only_after_success(
    qtbot, settings_stub, monkeypatch, succeeded
):
    del settings_stub
    settings = get_app_settings()
    settings.set(SettingsKey.BACKUP_LAST_VALIDATED_UTC, "previous")
    calls = []

    def backup(path):
        calls.append((path, threading.get_ident()))
        if not succeeded:
            raise OSError("disk full")
        return MaintenanceOutcome(MaintenanceStatus.SUCCESS, "Validated", path)

    page = make_page(qtbot, SimpleNamespace(create_encrypted_backup=backup))
    module = "silverestimate.ui.settings_data_page"
    monkeypatch.setattr(
        f"{module}.QFileDialog.getSaveFileName", lambda *a: ("backup", "")
    )
    monkeypatch.setattr(f"{module}.QMessageBox.information", lambda *a: None)
    monkeypatch.setattr(f"{module}.QMessageBox.critical", lambda *a: None)
    page._create_database_backup()
    assert calls[0][0] == "backup.sedbbackup"
    assert calls[0][1] != threading.get_ident()
    stamp = settings.get_text(SettingsKey.BACKUP_LAST_VALIDATED_UTC)
    assert (stamp != "previous") is succeeded
    # The label shows the stored UTC stamp as a local date and time.
    assert format_backup_time(stamp) in page.backup_status_label.text()
    assert not page._maintenance_active


def test_page_rejects_duplicate_maintenance(qtbot, settings_stub):
    del settings_stub
    page = make_page(qtbot, None)
    page._maintenance_active = True
    result = page._run_maintenance(lambda: pytest.fail("must not run"), "Duplicate")
    assert not result.succeeded
    assert "already active" in result.message


def test_real_settings_backup_restore_round_trip(
    qtbot, settings_stub, tmp_path, monkeypatch, confirmations
):
    from silverestimate.persistence.database_manager import DatabaseManager

    del settings_stub
    path = tmp_path / "live.db"
    backup = tmp_path / "backup.sedbbackup"
    db = DatabaseManager(str(path), "password", device_secret=b"S" * 32)
    messages = []
    page = make_page(qtbot, db, lambda: messages.append("Closing"))
    module = "silverestimate.ui.settings_data_page"
    monkeypatch.setattr(
        f"{module}.QFileDialog.getSaveFileName", lambda *a: (str(backup), "")
    )
    monkeypatch.setattr(
        f"{module}.QFileDialog.getOpenFileName", lambda *a: (str(backup), "")
    )
    confirmations.type_text("password")
    monkeypatch.setattr(
        f"{module}.QMessageBox.information", lambda *a: messages.append(a[1])
    )
    monkeypatch.setattr(
        f"{module}.QMessageBox.critical", lambda *a: messages.append(a[1])
    )
    try:
        db.conn.execute("INSERT INTO items(code,name) VALUES('A','Before')")
        db.conn.commit()
        page._create_database_backup()
        db.conn.execute("UPDATE items SET name='After'")
        db.conn.commit()
        page._restore_database()
        # The app only has to close; the data is already the backup's.
        assert db.conn.execute("SELECT name FROM items").fetchone()[0] == "Before"
        assert messages == ["Backup Created", "Closing"]

        backup.write_bytes(b"damaged")
        confirmations.type_text("password")
        page._restore_database()
        assert messages[2:] == ["Backup Not Restored"]
        assert db.conn.execute("SELECT name FROM items").fetchone()[0] == "Before"
    finally:
        db.close()
    reopened = DatabaseManager(str(path), "password", device_secret=b"S" * 32)
    try:
        assert reopened.conn.execute("SELECT name FROM items").fetchone()[0] == "Before"
    finally:
        reopened.close()


def test_restore_counts_as_done_when_only_reopening_fails(
    qtbot, settings_stub, tmp_path, monkeypatch, confirmations
):
    from silverestimate.persistence.database_maintenance import DatabaseMaintenanceJob
    from silverestimate.persistence.database_manager import DatabaseManager

    del settings_stub
    db = DatabaseManager(str(tmp_path / "live.db"), "password", device_secret=b"S" * 32)
    db.create_encrypted_backup(tmp_path / "backup.sedbbackup")
    closing = []
    page = make_page(qtbot, db, lambda: closing.append(True))

    def fail(job):
        raise RuntimeError("Could not reopen the database after maintenance.")

    monkeypatch.setattr(DatabaseMaintenanceJob, "resume_owner", fail)
    monkeypatch.setattr(
        "silverestimate.ui.settings_data_page.QFileDialog.getOpenFileName",
        lambda *a: (str(tmp_path / "backup.sedbbackup"), ""),
    )
    confirmations.type_text("password")
    page._restore_database()
    assert closing == [True]
