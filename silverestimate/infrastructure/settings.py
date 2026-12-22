"""Typed application-settings schema over the canonical QSettings backend."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Any

from PySide6.QtCore import QSettings

from .app_constants import SETTINGS_APP, SETTINGS_ORG

SETTINGS_SCHEMA_VERSION = 3


class SettingsKey(StrEnum):
    """Canonical keys for every production application preference."""

    SCHEMA_VERSION = "meta/settings_schema_version"
    BACKUP_LAST_VALIDATED_UTC = "backup/last_validated_utc"

    FONT_FAMILY = "font/family"
    FONT_SIZE = "font/size_float"
    FONT_BOLD = "font/bold"

    UI_MAIN_GEOMETRY = "ui/main_geometry"
    UI_MAIN_STATE = "ui/main_state"
    UI_SETTINGS_LAST_TAB = "ui/settings_last_tab"
    UI_FONT_FAMILY = "ui/font_family"
    UI_ROW_DENSITY = "ui/row_density"
    UI_ALTERNATING_ROWS = "ui/alternating_rows"
    UI_TABLE_FONT_SIZE = "ui/table_font_size"
    UI_BREAKDOWN_FONT_SIZE = "ui/breakdown_font_size"
    UI_FINAL_CALC_FONT_SIZE = "ui/final_calc_font_size"
    UI_ESTIMATE_TOTALS_SECTION_ORDER = "ui/estimate_totals_section_order"
    UI_ESTIMATE_PANEL_WIDTH = "ui/estimate_panel_width"

    PRINT_MARGINS = "print/margins"
    PRINT_DEFAULT_PRINTER = "print/default_printer"
    PRINT_PAGE_SIZE = "print/page_size"
    PRINT_PAGE_SIZE_NAME = "print/page_size_name"
    PRINT_PAGE_WIDTH_MM = "print/page_width_mm"
    PRINT_PAGE_HEIGHT_MM = "print/page_height_mm"
    PRINT_ORIENTATION = "print/orientation"
    PRINT_PREVIEW_ZOOM = "print/preview_zoom"
    PRINT_SHOW_TUNCH = "print/show_tunch"
    PRINT_LAST_EXPORT_DIR = "print/last_export_dir"

    RATES_LIVE_ENABLED = "rates/live_enabled"
    RATES_VERIFIED_SNAPSHOT = "rates/dda_last_verified_snapshot"

    LOGGING_LEVEL = "logging/level"
    LOGGING_AUTO_CLEANUP = "logging/auto_cleanup"
    LOGGING_CLEANUP_DAYS = "logging/cleanup_days"


class ApplicationSettings:
    """Normalize QSettings values and enforce the current settings schema."""

    def __init__(
        self,
        backend: QSettings | None = None,
        *,
        migrate: bool = True,
    ) -> None:
        self._backend = (
            QSettings(SETTINGS_ORG, SETTINGS_APP) if backend is None else backend
        )
        if migrate:
            migrate_settings(self._backend)

    def read(self, key: SettingsKey, default: object = None) -> object:
        return self._backend.value(str(key), default)

    def get_bool(self, key: SettingsKey, default: bool = False) -> bool:
        value = self.read(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"1", "true", "yes", "on", "enabled"}:
                return True
            if normalized in {"0", "false", "no", "off", "disabled", ""}:
                return False
        if value is None:
            return default
        return bool(value)

    def get_int(
        self,
        key: SettingsKey,
        default: int = 0,
        *,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> int:
        raw = self.read(key, default)
        try:
            value = int(raw) if isinstance(raw, (str, int, float)) else default
        except TypeError, ValueError:
            value = default
        if minimum is not None:
            value = max(minimum, value)
        if maximum is not None:
            value = min(maximum, value)
        return value

    def get_float(
        self,
        key: SettingsKey,
        default: float = 0.0,
        *,
        minimum: float | None = None,
        maximum: float | None = None,
    ) -> float:
        raw = self.read(key, default)
        try:
            value = float(raw) if isinstance(raw, (str, int, float)) else default
        except TypeError, ValueError:
            value = default
        if minimum is not None:
            value = max(minimum, value)
        if maximum is not None:
            value = min(maximum, value)
        return value

    def get_text(self, key: SettingsKey, default: str = "") -> str:
        value = self.read(key, default)
        if value is None:
            return default
        return str(value)

    def contains(self, key: SettingsKey) -> bool:
        return self._backend.contains(str(key))

    def set(self, key: SettingsKey, value: object) -> None:
        self._backend.setValue(str(key), value)

    def remove(self, key: SettingsKey) -> None:
        self._backend.remove(str(key))

    def sync(self) -> None:
        self._backend.sync()


def _stored_flag(backend: QSettings, key: str, default: bool) -> bool:
    value = backend.value(key, default)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}
    return bool(value)


def _migrate_to_v3(backend: QSettings) -> None:
    """Replace the four logging switches of v4.07 and earlier with one level."""
    old_keys = {
        "logging/debug_mode": False,
        "logging/enable_info": True,
        "logging/enable_critical": True,
        "logging/enable_debug": True,
    }
    if any(backend.contains(key) for key in old_keys):
        if _stored_flag(backend, "logging/debug_mode", False):
            level = "detailed"
        elif _stored_flag(backend, "logging/enable_info", True):
            level = "normal"
        else:
            level = "errors"
        backend.setValue(str(SettingsKey.LOGGING_LEVEL), level)
    for key in old_keys:
        backend.remove(key)


# Versions 1 and 2 are stamped only: every install already ran them, and a
# new install starts from the same defaults the code uses.
_MIGRATIONS: dict[int, Callable[[QSettings], None]] = {3: _migrate_to_v3}


def migrate_settings(backend: QSettings) -> int:
    """Apply ordered forward-only settings migrations and return the version."""
    version = _read_schema_version(backend)
    if version >= SETTINGS_SCHEMA_VERSION:
        return version
    for next_version in range(version + 1, SETTINGS_SCHEMA_VERSION + 1):
        migration = _MIGRATIONS.get(next_version)
        if migration is not None:
            migration(backend)
    backend.setValue(str(SettingsKey.SCHEMA_VERSION), SETTINGS_SCHEMA_VERSION)
    backend.sync()
    return SETTINGS_SCHEMA_VERSION


def _read_schema_version(backend: QSettings) -> int:
    raw: Any = backend.value(str(SettingsKey.SCHEMA_VERSION), 0)
    try:
        return max(0, int(raw))
    except TypeError, ValueError:
        return 0


def get_app_settings() -> ApplicationSettings:
    """Return the canonical typed application settings store."""
    return ApplicationSettings()


__all__ = [
    "ApplicationSettings",
    "SETTINGS_SCHEMA_VERSION",
    "SettingsKey",
    "get_app_settings",
    "migrate_settings",
]
