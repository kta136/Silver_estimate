from __future__ import annotations

import pytest

from silverestimate.infrastructure.settings import (
    ApplicationSettings,
    SettingsKey,
)
from silverestimate.ui import settings_logging_page as page_module
from silverestimate.ui.settings_logging_page import (
    LoggingSettingsState,
    SettingsLoggingController,
)


def _stored(settings: ApplicationSettings) -> dict[str, object]:
    return {key: settings.read(key) for key in SettingsKey if settings.contains(key)}


def _controller(
    monkeypatch,
    settings,
    *,
    reconfigure=lambda: None,
    cleanup=lambda _days: 0,
    open_logs_folder=lambda: True,
) -> SettingsLoggingController:
    """A controller whose logging runtime calls are replaced for the test."""
    logger_module = page_module.application_logger
    monkeypatch.setattr(logger_module, "reconfigure_logging", reconfigure)
    monkeypatch.setattr(
        logger_module,
        "cleanup_old_logs",
        lambda _folder, max_age_days: cleanup(max_age_days),
    )
    monkeypatch.setattr(page_module, "_open_logs_folder", open_logs_folder)
    return SettingsLoggingController(settings)


def test_load_state_normalizes_logging_values(make_settings) -> None:
    settings = make_settings(
        {
            "logging/level": "detailed",
            "logging/auto_cleanup": "enabled",
            "logging/cleanup_days": 900,
        }
    )

    state = SettingsLoggingController(settings).load_state()

    assert state == LoggingSettingsState(
        level="detailed",
        auto_cleanup=True,
        cleanup_days=365,
    )


def test_apply_state_persists_group_before_reconfiguring_runtime(
    monkeypatch, make_settings
) -> None:
    settings = make_settings()
    observed: list[dict[str, object]] = []
    controller = _controller(
        monkeypatch,
        settings,
        reconfigure=lambda: observed.append(dict(_stored(settings))),
    )
    state = LoggingSettingsState(
        level="errors",
        auto_cleanup=True,
        cleanup_days=30,
    )

    controller.apply_state(state)

    assert observed == [_stored(settings)]
    assert _stored(settings) == {
        "logging/level": "errors",
        "logging/auto_cleanup": True,
        "logging/cleanup_days": 30,
    }


def test_apply_failure_restores_previous_logging_state(
    monkeypatch, make_settings
) -> None:
    previous = LoggingSettingsState()
    settings = make_settings(
        {
            "logging/level": previous.level,
            "logging/auto_cleanup": previous.auto_cleanup,
            "logging/cleanup_days": previous.cleanup_days,
        }
    )
    attempts = 0

    def reconfigure() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("handler setup failed")

    controller = _controller(monkeypatch, settings, reconfigure=reconfigure)

    with pytest.raises(RuntimeError, match="handler setup failed"):
        controller.apply_state(LoggingSettingsState(level="detailed", cleanup_days=90))

    assert controller.load_state() == previous
    assert attempts == 2


def test_cleanup_and_folder_actions_report_their_outcomes(
    monkeypatch, make_settings
) -> None:
    controller = _controller(
        monkeypatch,
        make_settings(),
        cleanup=lambda days: days + 2,
        open_logs_folder=lambda: False,
    )

    assert controller.cleanup_logs(5) == (True, "Removed 7 old log files.")
    succeeded, message = controller.cleanup_logs(0)
    assert not succeeded and "between 1 and 365" in message
    assert controller.open_logs_folder() == (
        "The operating system could not open the logs folder."
    )


def test_an_unknown_stored_level_falls_back_to_normal_and_cannot_be_applied(
    make_settings,
) -> None:
    settings = make_settings({"logging/level": "verbose"})
    controller = SettingsLoggingController(settings)

    assert controller.load_state().level == "normal"
    with pytest.raises(ValueError, match="detail level"):
        controller.validate_state(LoggingSettingsState(level="verbose"))
