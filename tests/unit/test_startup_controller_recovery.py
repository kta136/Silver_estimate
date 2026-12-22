import logging

import pytest

from silverestimate.controllers import startup_controller as startup_module
from silverestimate.controllers.authentication import AuthenticationResult
from silverestimate.controllers.startup_controller import (
    StartupController,
    StartupStatus,
)
from silverestimate.security.credential_store import CredentialStoreError


def _never(*_args, **_kwargs):
    raise AssertionError("The database must stay closed.")


def test_authenticate_cancelled_skips_database_initialization(monkeypatch):
    monkeypatch.setattr(startup_module, "run_authentication", lambda *_a, **_k: None)
    monkeypatch.setattr(StartupController, "_initialize_database", _never)

    controller = StartupController(logger=logging.getLogger("test-startup-cancel"))
    result = controller.authenticate_and_prepare()

    assert result.status == StartupStatus.CANCELLED


def test_authenticate_wipe_skips_database_initialization(monkeypatch):
    calls = {"wipe": 0}

    def _wipe(**kwargs):
        calls["wipe"] += 1

    monkeypatch.setattr(
        startup_module,
        "run_authentication",
        lambda *_a, **_k: AuthenticationResult(wipe_requested=True, silent=False),
    )
    monkeypatch.setattr(startup_module, "perform_data_wipe", _wipe)
    monkeypatch.setattr(StartupController, "_initialize_database", _never)

    controller = StartupController(logger=logging.getLogger("test-startup-wipe"))
    result = controller.authenticate_and_prepare()

    assert result.status == StartupStatus.WIPED
    assert calls["wipe"] == 1


@pytest.mark.parametrize("silent", [False, True])
def test_a_failed_wipe_is_reported_once_and_opens_nothing(monkeypatch, caplog, silent):
    def fail(**_kwargs):
        raise OSError("file in use")

    shown = []
    monkeypatch.setattr(
        startup_module,
        "run_authentication",
        lambda *_a, **_k: AuthenticationResult(wipe_requested=True, silent=silent),
    )
    monkeypatch.setattr(startup_module, "perform_data_wipe", fail)
    monkeypatch.setattr(StartupController, "_initialize_database", _never)
    monkeypatch.setattr(
        startup_module.QMessageBox, "critical", lambda *args: shown.append(args[1:])
    )

    controller = StartupController(logger=logging.getLogger("test-startup-wipe-fail"))
    result = controller.authenticate_and_prepare()

    assert result.status == StartupStatus.FAILED
    message = "A critical error occurred during data wipe: file in use"
    assert shown == [("Data Wipe Error", message)]
    # A silent wipe leaves no trace in the log.
    assert (message in caplog.text) is not silent


def test_device_binding_refuses_existing_bound_database_without_local_secret(
    tmp_path, monkeypatch, settings_stub
):
    path = tmp_path / "estimation.db"
    path.write_bytes(b"bound-database")
    monkeypatch.setattr(startup_module, "DB_PATH", str(path))

    controller = StartupController(logger=logging.getLogger("test-device-binding"))

    with pytest.raises(CredentialStoreError, match="copied databases"):
        controller._prepare_device_binding()
