from __future__ import annotations

from silverestimate.persistence.database_manager import (
    MaintenanceOutcome,
    MaintenanceStatus,
)
from silverestimate.ui.settings_data_page import SettingsDataController


class _DatabaseStub:
    def __init__(self, status=MaintenanceStatus.SUCCESS) -> None:
        self.status = status
        self.backup_destinations: list[str] = []

    def create_encrypted_backup(self, destination: str) -> MaintenanceOutcome:
        self.backup_destinations.append(destination)
        return MaintenanceOutcome(self.status, "Backup result.", destination)


def test_database_backup_returns_an_explicit_outcome() -> None:
    database = _DatabaseStub()

    backup = SettingsDataController(lambda: database).create_database_backup(
        "counter-backup"
    )

    assert backup.succeeded
    assert backup.message == "Backup result."
    assert backup.path == "counter-backup.sedbbackup"
    assert database.backup_destinations == ["counter-backup.sedbbackup"]


def test_backup_and_restore_need_a_database() -> None:
    unavailable = SettingsDataController(lambda: None)

    assert not unavailable.create_database_backup("backup").succeeded
    assert not unavailable.restore_database("backup", "password").succeeded


def test_a_backup_that_did_not_succeed_is_never_reported_as_made() -> None:
    database = _DatabaseStub(MaintenanceStatus.ROLLED_BACK)

    backup = SettingsDataController(lambda: database).create_database_backup(
        "counter-backup"
    )

    assert not backup.succeeded
    assert backup.message == "Backup result."
