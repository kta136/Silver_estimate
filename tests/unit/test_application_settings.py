from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QSettings

from silverestimate.infrastructure.settings import (
    SETTINGS_SCHEMA_VERSION,
    ApplicationSettings,
    SettingsKey,
    migrate_settings,
)


class RecordingSettings(QSettings):
    """Real settings in a temporary file that count how often they are written."""

    def __init__(self, path: Path, values: dict[str, object]) -> None:
        super().__init__(str(path), QSettings.Format.IniFormat)
        self.sync_count = 0
        for key, value in values.items():
            self.setValue(key, value)

    def sync(self) -> None:
        self.sync_count += 1
        super().sync()


@pytest.fixture
def make_backend(tmp_path):
    return lambda values: RecordingSettings(tmp_path / "settings.ini", values)


def test_typed_settings_normalize_values_and_enforce_ranges(make_backend) -> None:
    backend = make_backend(
        {
            str(SettingsKey.RATES_LIVE_ENABLED): "yes",
            str(SettingsKey.LOGGING_CLEANUP_DAYS): "999",
            str(SettingsKey.PRINT_PREVIEW_ZOOM): "0.05",
            str(SettingsKey.PRINT_DEFAULT_PRINTER): 42,
        }
    )
    settings = ApplicationSettings(backend, migrate=False)

    assert settings.get_bool(SettingsKey.RATES_LIVE_ENABLED)
    assert (
        settings.get_int(
            SettingsKey.LOGGING_CLEANUP_DAYS,
            30,
            minimum=1,
            maximum=365,
        )
        == 365
    )
    assert (
        settings.get_float(
            SettingsKey.PRINT_PREVIEW_ZOOM,
            1.0,
            minimum=0.25,
            maximum=4.0,
        )
        == 0.25
    )
    assert settings.get_text(SettingsKey.PRINT_DEFAULT_PRINTER) == "42"


def test_future_settings_schema_is_left_untouched(make_backend) -> None:
    future_version = SETTINGS_SCHEMA_VERSION + 4
    backend = make_backend(
        {
            str(SettingsKey.SCHEMA_VERSION): future_version,
            str(SettingsKey.PRINT_PAGE_SIZE): "Letter / ANSI A",
            "rates/refresh_interval_sec": 15,
        }
    )

    assert migrate_settings(backend) == future_version
    assert backend.value(str(SettingsKey.PRINT_PAGE_SIZE)) == "Letter / ANSI A"
    assert backend.value("rates/refresh_interval_sec") == 15
    assert backend.sync_count == 0


def test_current_settings_schema_does_not_force_a_backend_sync(make_backend) -> None:
    backend = make_backend({str(SettingsKey.SCHEMA_VERSION): SETTINGS_SCHEMA_VERSION})

    assert migrate_settings(backend) == SETTINGS_SCHEMA_VERSION
    assert backend.sync_count == 0


@pytest.mark.parametrize(
    ("stored", "level"),
    [
        ({"logging/debug_mode": "true"}, "detailed"),
        ({"logging/enable_info": False}, "errors"),
        ({"logging/enable_critical": False, "logging/enable_debug": True}, "normal"),
        ({}, None),
    ],
)
def test_v3_migration_turns_the_four_logging_switches_into_one_level(
    stored, level, make_backend
):
    backend = make_backend(
        {str(SettingsKey.SCHEMA_VERSION): 2, "logging/cleanup_days": 7, **stored}
    )

    assert migrate_settings(backend) == SETTINGS_SCHEMA_VERSION == 3

    assert backend.value("logging/level") == level
    assert backend.value("logging/cleanup_days") == 7
    assert not any(
        backend.contains(key)
        for key in (
            "logging/debug_mode",
            "logging/enable_info",
            "logging/enable_critical",
            "logging/enable_debug",
        )
    )
