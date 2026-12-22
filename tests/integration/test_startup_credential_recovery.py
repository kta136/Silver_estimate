"""Finishing an interrupted password change must never cost the shop its data."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from silverestimate.controllers import startup_controller as startup_module
from silverestimate.controllers.startup_controller import (
    StartupController,
    StartupStatus,
)
from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.security import credential_store
from silverestimate.services import auth_service
from tests.vault_support import TwinVault

OLD, NEW = "old-password", "new-password"
RECOVERY = {"old": "old-recovery", "new": "new-recovery"}


@pytest.fixture()
def shop(tmp_path, monkeypatch, settings_stub, qt_app):
    """A database whose password change stopped before the vault was updated."""
    folder = tmp_path / "database"
    folder.mkdir()
    path = folder / "estimation.db"
    vault = TwinVault()
    monkeypatch.setattr(credential_store, "vault", vault)
    monkeypatch.setattr(startup_module, "DB_PATH", str(path))
    monkeypatch.setattr(
        startup_module,
        "run_authentication",
        lambda *a, **k: auth_service.run_authentication(*a, **k),
    )
    monkeypatch.setattr(
        startup_module,
        "perform_data_wipe",
        lambda **_k: pytest.fail("signing in must not wipe the data"),
    )
    messages = []
    for level in ("information", "warning", "critical"):
        monkeypatch.setattr(
            QMessageBox, level, lambda *a, kind=level: messages.append((kind, a[1]))
        )

    hashes = {word: auth_service.hash_password(word) for word in (OLD, NEW)}
    recovery = {age: auth_service.hash_password(word) for age, word in RECOVERY.items()}
    database = DatabaseManager(
        str(path), OLD, device_secret=credential_store.create_device_binding_secret()
    )
    assert database.add_item("A", "Kept item", 90.0, "WT", 1.0)
    database.create_encrypted_backup(folder / "shop.sedbbackup")
    for kind, value in {
        "main": hashes[OLD],
        "backup": recovery["old"],
        "pending_main": hashes[NEW],
        "pending_backup": recovery["new"],
        "recovery_main": hashes[OLD],
        "recovery_backup": recovery["old"],
    }.items():
        credential_store.set_password_hash(kind, value)
    database.change_passwords(NEW)
    database.close()
    return path, vault, messages


def _sign_in(monkeypatch, word):
    class Login:
        def __init__(self, *_args, **_kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def was_reset_requested(self):
            return False

        def get_password(self):
            return word

    monkeypatch.setattr(auth_service, "LoginDialog", Login)
    return StartupController().authenticate_and_prepare()


def _assert_data_opened(result, path):
    assert result.status is StartupStatus.OK
    try:
        row = result.db.conn.execute("SELECT name FROM items").fetchone()
        assert row[0] == "Kept item"
    finally:
        result.db.close()
    assert (path.parent / "shop.sedbbackup").is_file()


def _refuse(monkeypatch, method, refused_kind):
    real = getattr(credential_store, method)

    def guarded(kind, *args, **kwargs):
        if kind == refused_kind:
            raise credential_store.CredentialStoreError("Windows refused")
        return real(kind, *args, **kwargs)

    monkeypatch.setattr(credential_store, method, guarded)
    return lambda: monkeypatch.setattr(credential_store, method, real)


@pytest.mark.parametrize(
    "refused", ["pending_main", "pending_backup", "recovery_main", "recovery_backup"]
)
def test_a_leftover_entry_that_stays_costs_nothing(shop, monkeypatch, refused):
    path, _vault, messages = shop
    allow = _refuse(monkeypatch, "delete_password_hash", refused)

    _assert_data_opened(_sign_in(monkeypatch, NEW), path)
    assert messages == [("information", "Passwords Saved")]

    allow()
    _assert_data_opened(_sign_in(monkeypatch, NEW), path)
    if refused == "pending_main":
        assert credential_store.get_password_hash(refused) is None


@pytest.mark.parametrize("refused", ["main", "backup"])
def test_passwords_that_cannot_be_saved_are_finished_next_time(
    shop, monkeypatch, refused
):
    path, _vault, messages = shop
    allow = _refuse(monkeypatch, "set_password_hash", refused)

    _assert_data_opened(_sign_in(monkeypatch, NEW), path)
    assert messages == [("warning", "Passwords Not Saved Yet")]
    assert credential_store.get_password_hash("pending_main") is not None

    allow()
    _assert_data_opened(_sign_in(monkeypatch, NEW), path)
    assert messages[-1] == ("information", "Passwords Saved")
    assert credential_store.get_password_hash("pending_main") is None
    main = credential_store.get_password_hash("main")
    backup = credential_store.get_password_hash("backup")
    assert auth_service.verify_password(main, NEW)
    assert auth_service.verify_password(backup, RECOVERY["new"])
