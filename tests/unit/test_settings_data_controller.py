from __future__ import annotations

from dataclasses import replace

import pytest

from silverestimate.persistence.database_manager import (
    MaintenanceOutcome,
    MaintenanceStatus,
)
from silverestimate.services.main_commands import MainCommandOutcome, MainCommandStatus
from silverestimate.ui.settings_data_page import (
    DataManagementActions,
    SettingsDataController,
)

SUCCEEDED = MainCommandOutcome(MainCommandStatus.SUCCESS)


class _DatabaseStub:
    def __init__(self, status=MaintenanceStatus.SUCCESS) -> None:
        self.status = status
        self.backup_destinations: list[str] = []

    def create_encrypted_backup(self, destination: str) -> MaintenanceOutcome:
        self.backup_destinations.append(destination)
        return MaintenanceOutcome(self.status, "Backup result.", destination)


def _actions(calls: list[str], outcome=SUCCEEDED) -> DataManagementActions:
    def record(name: str) -> MainCommandOutcome:
        calls.append(name)
        return outcome

    return DataManagementActions(
        delete_all_estimates=lambda: record("delete_estimates"),
        delete_vouchers_by_range=lambda: record("delete_range"),
        delete_all_data=lambda: record("delete_data"),
        restore_item_catalog=lambda: record("restore_catalog"),
        create_item_catalog_backup=lambda: record("backup_catalog"),
        close_after_restore=lambda: calls.append("close"),
    )


def test_high_level_data_commands_use_narrow_injected_actions() -> None:
    calls: list[str] = []
    controller = SettingsDataController(lambda: None, _actions(calls))

    outcomes = (
        controller.delete_all_estimates(),
        controller.delete_vouchers_by_range(),
        controller.delete_all_data(),
        controller.restore_item_catalog(),
        controller.create_item_catalog_backup(),
    )

    assert all(outcome.succeeded for outcome in outcomes)
    assert calls == [
        "delete_estimates",
        "delete_range",
        "delete_data",
        "restore_catalog",
        "backup_catalog",
    ]


def test_database_backup_returns_an_explicit_outcome() -> None:
    database = _DatabaseStub()
    controller = SettingsDataController(lambda: database, _actions([]))

    backup = controller.create_database_backup("counter-backup")

    assert backup.succeeded
    assert backup.message == "Backup result."
    assert backup.path == "counter-backup.sedbbackup"
    assert database.backup_destinations == ["counter-backup.sedbbackup"]


def test_database_actions_report_unavailable_or_failed_dependencies() -> None:
    unavailable = SettingsDataController(lambda: None, _actions([]))

    assert not unavailable.create_database_backup("backup").succeeded
    assert not unavailable.restore_database("backup", "password").succeeded

    def fail() -> MainCommandOutcome:
        raise RuntimeError("wipe failed")

    controller = SettingsDataController(
        lambda: None, replace(_actions([]), delete_all_data=fail)
    )

    failed = controller.delete_all_data()
    assert not failed.succeeded
    assert failed.message == "wipe failed"


@pytest.mark.parametrize(
    ("status", "succeeded", "cancelled"),
    [
        (MainCommandStatus.SUCCESS, True, False),
        (MainCommandStatus.STARTED, True, False),
        (MainCommandStatus.CANCELLED, False, True),
        (MainCommandStatus.FAILED, False, False),
    ],
)
def test_a_command_reports_its_own_outcome(status, succeeded, cancelled) -> None:
    actions = _actions([], MainCommandOutcome(status, "What happened."))

    result = SettingsDataController(lambda: None, actions).delete_all_estimates()

    assert (result.succeeded, result.cancelled) == (succeeded, cancelled)
    assert result.message == "What happened."


def test_a_backup_that_did_not_succeed_is_never_reported_as_made() -> None:
    database = _DatabaseStub(MaintenanceStatus.ROLLED_BACK)

    backup = SettingsDataController(
        lambda: database, _actions([])
    ).create_database_backup("counter-backup")

    assert not backup.succeeded
    assert backup.message == "Backup result."
