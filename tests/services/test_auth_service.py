import logging

import pytest

from silverestimate.security import credential_store
from silverestimate.services import auth_service


def test_verify_password_contains_an_unavailable_verifier(monkeypatch, caplog):
    class _UnavailablePasswordService:
        @staticmethod
        def verify_password(stored, provided):
            raise RuntimeError("unavailable")

    monkeypatch.setattr(
        auth_service,
        "_password_service",
        _UnavailablePasswordService(),
    )

    assert not auth_service.verify_password(
        "stored-hash",
        "provided-password",
        logger=logging.getLogger("test-auth-unavailable-verifier"),
    )
    assert "Password verifier is unavailable" in caplog.text


def test_perform_data_wipe_removes_files(tmp_path, monkeypatch, settings_stub):
    db_file = tmp_path / "estimation.db"
    db_file.write_text("encrypted")
    # A restore that was cut short leaves a copy of the data in its folder.
    unfinished = tmp_path / ".silverestimate-restore-abc"
    unfinished.mkdir()
    (unfinished / "replaced.sqlcipher").write_text("encrypted")

    credential_store.set_password_hash("main", "hash")
    credential_store.set_password_hash("backup", "backup")
    device_secret = credential_store.create_device_binding_secret()

    auth_service.perform_data_wipe(
        db_path=str(db_file), logger=logging.getLogger("test-wipe")
    )

    assert not db_file.exists()
    assert not unfinished.exists()
    assert credential_store.get_password_hash("main") is None
    assert credential_store.get_password_hash("backup") is None
    assert credential_store.get_device_binding_secret() is None
    assert len(device_secret) == 32


def test_perform_data_wipe_silent_removes_logs(tmp_path, monkeypatch, settings_stub):
    db_file = tmp_path / "estimation.db"
    db_file.write_text("encrypted")

    log_root = tmp_path / "logs"
    (log_root / "older").mkdir(parents=True)
    (log_root / "silver_app.log").write_text("log")
    (log_root / "older" / "old.log").write_text("old log")

    credential_store.set_password_hash("main", "hash")

    def _get_log_config():
        return {
            "log_dir": str(log_root),
            "debug_mode": False,
            "enable_info": True,
            "enable_error": True,
            "enable_debug": False,
            "auto_cleanup": False,
            "cleanup_days": 1,
        }

    monkeypatch.setattr(
        "silverestimate.infrastructure.logger.get_log_config",
        _get_log_config,
        raising=False,
    )

    auth_service.perform_data_wipe(
        db_path=str(db_file),
        logger=logging.getLogger("test-wipe-silent"),
        silent=True,
    )

    assert not log_root.exists()


def test_a_file_that_cannot_be_deleted_keeps_the_passwords(
    tmp_path, monkeypatch, settings_stub
):
    db_file = tmp_path / "estimation.db"
    db_file.write_text("encrypted")

    credential_store.set_password_hash("main", "hash")

    def _boom(path, *, missing_ok=False):  # noqa: ARG001
        raise OSError("boom")

    monkeypatch.setattr(auth_service.Path, "unlink", _boom)

    with pytest.raises(OSError, match="boom"):
        auth_service.perform_data_wipe(
            db_path=str(db_file), logger=logging.getLogger("test-wipe-fail")
        )

    assert db_file.exists()
    # Secure store should still contain the credential because wipe failed.
    assert credential_store.get_password_hash("main") == "hash"
