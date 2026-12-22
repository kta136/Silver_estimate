"""Restore from Settings with an unfinished estimate still on screen."""

import logging

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from silverestimate.controllers import live_rate_controller
from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.ui.main_window import MainWindow
from silverestimate.ui.settings_dialog import SettingsDialog
from tests.ui.test_main_window_interactions import StubLiveRateController


@pytest.mark.parametrize("opened", [True, False], ids=["reopens", "cannot-reopen"])
def test_nothing_on_screen_reaches_the_restored_database(
    qtbot, qt_app, settings_stub, tmp_path, monkeypatch, confirmations, opened
):
    del settings_stub
    path, backup = tmp_path / "live.db", tmp_path / "copy.sedbbackup"
    quits, messages, during_message = [], [], []
    monkeypatch.setattr(QApplication, "quit", lambda *_: quits.append(True))
    monkeypatch.setattr(
        live_rate_controller, "LiveRateController", StubLiveRateController
    )
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(backup), ""))
    quit_on_close = qt_app.quitOnLastWindowClosed()
    qt_app.setQuitOnLastWindowClosed(False)

    db = DatabaseManager(str(path), "password", device_secret=b"S" * 32)
    db.conn.execute("INSERT INTO items(code,name) VALUES('A','Before')")
    db.conn.commit()
    db.create_encrypted_backup(backup)
    db.conn.execute("UPDATE items SET name='After'")
    db.conn.commit()

    window = MainWindow(db_manager=db, logger=logging.getLogger("test.restore"))
    qtbot.addWidget(window)
    entry = window.estimate_widget
    window.show()
    qtbot.waitUntil(lambda: entry.draft_recovery._started, timeout=3000)
    qtbot.keyClicks(entry.note_edit, "Unfinished")
    assert entry.has_unsaved_changes()
    assert entry.draft_recovery.flush()
    assert db.draft_repository.load() is not None

    def announce(*args):
        # The message runs its own event loop, so a running autosave would write here.
        messages.append(args[1])
        qtbot.keyClicks(entry.note_edit, " and typed later")
        qtbot.wait(2300)
        during_message.append(
            db.draft_repository.load() if db.conn is not None else None
        )

    monkeypatch.setattr(QMessageBox, "information", announce)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: pytest.fail(str(a[1:])))
    if not opened:
        monkeypatch.setattr(
            "silverestimate.persistence.database_maintenance."
            "DatabaseMaintenanceJob.resume_owner",
            lambda job: (_ for _ in ()).throw(RuntimeError("cannot reopen")),
        )
    dialog = SettingsDialog(main_window_ref=window, parent=window)
    try:
        confirmations.type_text("password")
        dialog.data_page.restore_database_backup_button.click()
        assert messages == ["Backup Restored"]
        assert during_message == [None]
        assert quits and db.conn is None
        assert not confirmations.shown
    finally:
        dialog.deleteLater()
        qt_app.setQuitOnLastWindowClosed(quit_on_close)

    restored = DatabaseManager(str(path), "password", device_secret=b"S" * 32)
    try:
        assert restored.conn.execute("SELECT name FROM items").fetchone()[0] == "Before"
        assert restored.draft_repository.load() is None
    finally:
        restored.close()
