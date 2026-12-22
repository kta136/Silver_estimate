import logging

import pytest
from PySide6.QtWidgets import QDialog

from silverestimate.controllers import authentication
from silverestimate.security import credential_store
from silverestimate.security.password_service import PasswordVerification
from silverestimate.services import auth_service


class _MessageBoxStub:
    information_calls = []
    warning_calls = []
    critical_calls = []

    @classmethod
    def reset(cls):
        cls.information_calls = []
        cls.warning_calls = []
        cls.critical_calls = []

    @classmethod
    def information(cls, *args, **kwargs):
        cls.information_calls.append((args, kwargs))
        return None

    @classmethod
    def warning(cls, *args, **kwargs):
        cls.warning_calls.append((args, kwargs))
        return None

    @classmethod
    def critical(cls, *args, **kwargs):
        cls.critical_calls.append((args, kwargs))
        return None


class _PasswordServiceStub:
    def __init__(
        self,
        *,
        matches=(),
    ):
        self._matches = set(matches)

    @staticmethod
    def hash_password(value):
        return f"hashed-{value}"

    def verify_password(self, stored, provided):
        verified = (stored, provided) in self._matches
        return PasswordVerification(verified=verified)


def test_run_authentication_first_time(tmp_path, monkeypatch, settings_stub):
    _MessageBoxStub.reset()

    class _SetupDialog:
        def __init__(self, is_setup=False, parent=None):
            assert is_setup is True

        def exec(self):
            return QDialog.DialogCode.Accepted

        def get_password(self):
            return "primary-pass"

        def get_backup_password(self):
            return "backup-pass"

    monkeypatch.setattr(authentication, "LoginDialog", _SetupDialog)
    monkeypatch.setattr(auth_service, "_password_service", _PasswordServiceStub())
    monkeypatch.setattr(authentication, "QMessageBox", _MessageBoxStub)

    result = authentication.run_authentication(
        logging.getLogger("test-auth-setup"),
        db_path=str(tmp_path / "estimation.db"),
    )

    assert isinstance(result, authentication.AuthenticationResult)
    assert result.password == "primary-pass"
    assert result.wipe_requested is False
    assert result.pending_main_hash == "hashed-primary-pass"
    assert result.pending_backup_hash == "hashed-backup-pass"
    assert credential_store.get_password_hash("main") is None
    assert credential_store.get_password_hash("backup") is None


def test_existing_database_without_local_credentials_fails_closed(
    tmp_path, monkeypatch, settings_stub
):
    _MessageBoxStub.reset()
    db_path = tmp_path / "estimation.db"
    db_path.write_bytes(b"encrypted-database")

    class _UnexpectedDialog:
        def __init__(self, *args, **kwargs):
            raise AssertionError("A foreign database must not start setup")

    monkeypatch.setattr(authentication, "LoginDialog", _UnexpectedDialog)
    monkeypatch.setattr(authentication, "QMessageBox", _MessageBoxStub)

    result = authentication.run_authentication(
        logging.getLogger("test-auth-foreign-db"),
        db_path=str(db_path),
    )

    assert result is None
    assert _MessageBoxStub.critical_calls
    assert (
        "copied database cannot be adopted" in _MessageBoxStub.critical_calls[0][0][2]
    )


def test_run_authentication_existing_password(monkeypatch, settings_stub):
    _MessageBoxStub.reset()
    credential_store.set_password_hash("main", "stored-hash")
    credential_store.set_password_hash("backup", "backup-hash")

    class _LoginDialog:
        def __init__(self, is_setup=False, parent=None):
            assert is_setup is False

        def exec(self):
            return QDialog.DialogCode.Accepted

        def was_reset_requested(self):
            return False

        def get_password(self):
            return "secret"

    monkeypatch.setattr(authentication, "LoginDialog", _LoginDialog)
    monkeypatch.setattr(
        auth_service,
        "_password_service",
        _PasswordServiceStub(matches={("stored-hash", "secret")}),
    )
    monkeypatch.setattr(authentication, "QMessageBox", _MessageBoxStub)

    result = authentication.run_authentication(logging.getLogger("test-auth-login"))

    assert isinstance(result, authentication.AuthenticationResult)
    assert result.password == "secret"
    assert result.wipe_requested is False
    assert credential_store.get_password_hash("main") == "stored-hash"
    assert credential_store.get_password_hash("backup") == "backup-hash"


def test_run_authentication_recovers_pending_first_setup_credentials(
    tmp_path, monkeypatch, settings_stub
):
    _MessageBoxStub.reset()
    credential_store.set_password_hash("pending_main", "pending-main")
    credential_store.set_password_hash("pending_backup", "pending-backup")

    class _LoginDialog:
        def __init__(self, is_setup=False, parent=None):
            assert is_setup is False

        def exec(self):
            return QDialog.DialogCode.Accepted

        def was_reset_requested(self):
            return False

        def get_password(self):
            return "secret"

    monkeypatch.setattr(authentication, "LoginDialog", _LoginDialog)
    monkeypatch.setattr(
        auth_service,
        "_password_service",
        _PasswordServiceStub(matches={("pending-main", "secret")}),
    )
    monkeypatch.setattr(authentication, "QMessageBox", _MessageBoxStub)

    result = authentication.run_authentication(
        logging.getLogger("test-auth-pending-setup"),
        db_path=str(tmp_path / "estimation.db"),
    )

    assert isinstance(result, authentication.AuthenticationResult)
    assert result.password == "secret"
    assert result.pending_main_hash == "pending-main"
    assert result.pending_backup_hash == "pending-backup"


def test_run_authentication_secondary_password_triggers_silent_wipe(
    monkeypatch, settings_stub
):
    _MessageBoxStub.reset()
    credential_store.set_password_hash("main", "stored-hash")
    credential_store.set_password_hash("backup", "backup-hash")

    class _LoginDialog:
        def __init__(self, is_setup=False, parent=None):
            assert is_setup is False

        def exec(self):
            return QDialog.DialogCode.Accepted

        def was_reset_requested(self):
            return False

        def get_password(self):
            return "panic"

    monkeypatch.setattr(authentication, "LoginDialog", _LoginDialog)
    monkeypatch.setattr(
        auth_service,
        "_password_service",
        _PasswordServiceStub(matches={("backup-hash", "panic")}),
    )
    monkeypatch.setattr(authentication, "QMessageBox", _MessageBoxStub)

    result = authentication.run_authentication(logging.getLogger("test-auth-secondary"))

    assert isinstance(result, authentication.AuthenticationResult)
    assert result.wipe_requested is True
    assert result.silent is True


def test_run_authentication_retries_after_incorrect_password(
    monkeypatch, settings_stub
):
    _MessageBoxStub.reset()
    credential_store.set_password_hash("main", "stored-hash")
    credential_store.set_password_hash("backup", "backup-hash")

    attempts = {"count": 0}

    class _LoginDialog:
        def __init__(self, is_setup=False, parent=None):
            assert is_setup is False
            attempts["count"] += 1
            self._attempt = attempts["count"]

        def exec(self):
            return QDialog.DialogCode.Accepted

        def was_reset_requested(self):
            return False

        def get_password(self):
            return "wrong-pass" if self._attempt == 1 else "secret"

    monkeypatch.setattr(authentication, "LoginDialog", _LoginDialog)
    monkeypatch.setattr(
        auth_service,
        "_password_service",
        _PasswordServiceStub(matches={("stored-hash", "secret")}),
    )
    monkeypatch.setattr(authentication, "QMessageBox", _MessageBoxStub)

    result = authentication.run_authentication(logging.getLogger("test-auth-retry"))

    assert isinstance(result, authentication.AuthenticationResult)
    assert result.password == "secret"
    assert result.wipe_requested is False
    assert attempts["count"] == 2
    assert len(_MessageBoxStub.warning_calls) == 1


@pytest.mark.parametrize(
    "stored,wipes,pending",
    [
        # A password that opens the data never wipes it, whatever else it matches.
        ({"main": "x", "backup": "it", "pending_main": "it"}, False, "it"),
        ({"main": "it", "backup": "x", "pending_backup": "it"}, False, None),
        # Each recovery password counts, also one left without its partner.
        ({"main": "x", "backup": "y", "pending_backup": "it"}, True, None),
        ({"pending_main": "x", "pending_backup": "y", "backup": "it"}, True, None),
    ],
)
def test_an_interrupted_password_change_keeps_the_meaning_of_each_password(
    monkeypatch, settings_stub, stored, wipes, pending
):
    for kind, value in stored.items():
        credential_store.set_password_hash(kind, value)

    class _LoginDialog:
        def __init__(self, is_setup=False, parent=None):
            assert is_setup is False

        def exec(self):
            return QDialog.DialogCode.Accepted

        def was_reset_requested(self):
            return False

        def get_password(self):
            return "typed"

    monkeypatch.setattr(authentication, "LoginDialog", _LoginDialog)
    monkeypatch.setattr(
        auth_service,
        "_password_service",
        _PasswordServiceStub(matches={("it", "typed")}),
    )

    result = authentication.run_authentication(logging.getLogger("test-auth-mixed"))

    assert (result.wipe_requested, result.silent) == (wipes, wipes)
    assert result.password == (None if wipes else "typed")
    assert result.pending_main_hash == pending


@pytest.mark.parametrize(
    "stored",
    [
        {"main": "it", "pending_backup": "it"},
        {"recovery_main": "it", "recovery_backup": "it"},
    ],
)
def test_no_complete_pair_of_passwords_refuses_an_existing_database(
    tmp_path, monkeypatch, settings_stub, stored
):
    _MessageBoxStub.reset()
    for kind, value in stored.items():
        credential_store.set_password_hash(kind, value)
    path = tmp_path / "estimation.db"
    path.write_bytes(b"encrypted-database")
    monkeypatch.setattr(authentication, "QMessageBox", _MessageBoxStub)

    result = authentication.run_authentication(
        logging.getLogger("test-auth-half"), db_path=str(path)
    )

    assert result is None
    assert _MessageBoxStub.critical_calls[0][0][1] == "Device Binding Error"
