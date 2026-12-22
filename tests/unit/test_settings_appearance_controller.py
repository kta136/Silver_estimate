from __future__ import annotations

import pytest

from silverestimate.infrastructure.settings import (
    ApplicationSettings,
    SettingsKey,
)
from silverestimate.services.settings_service import FontSettings
from silverestimate.ui.settings_appearance_page import (
    AppearanceSettingsActions,
    AppearanceSettingsState,
    SettingsAppearanceController,
)


def _stored(settings: ApplicationSettings) -> dict[str, object]:
    return {key: settings.read(key) for key in SettingsKey if settings.contains(key)}


def _recording_actions(
    calls: list[tuple[str, object]],
    *,
    rejected: str | None = None,
) -> AppearanceSettingsActions:
    def record(label: str, value: object) -> bool:
        calls.append((label, value))
        return label != rejected

    return AppearanceSettingsActions(
        apply_table_font_size=lambda value: record("table", value),
        apply_breakdown_font_size=lambda value: record("breakdown", value),
        apply_final_calc_font_size=lambda value: record("final", value),
    )


def test_load_state_normalizes_invalid_and_out_of_range_values(make_settings) -> None:
    settings = make_settings(
        {
            "font/family": "",
            "font/size_float": "invalid",
            "font/bold": "yes",
            "ui/table_font_size": 99,
            "ui/breakdown_font_size": -4,
            "ui/final_calc_font_size": "huge",
            # Left over from versions that could move the totals panel.
            "ui/estimate_totals_position": "bottom",
        }
    )
    controller = SettingsAppearanceController(
        settings,
        _recording_actions([]),
    )

    assert controller.load_state() == AppearanceSettingsState(
        print_font=FontSettings("Arial", 8.0, True),
        table_font_size=16,
        breakdown_font_size=7,
        final_calc_font_size=16,
    )


def test_apply_state_uses_narrow_actions_then_persists_typed_values(
    make_settings,
) -> None:
    settings = make_settings()
    calls: list[tuple[str, object]] = []
    controller = SettingsAppearanceController(
        settings,
        _recording_actions(calls),
    )
    state = AppearanceSettingsState(
        print_font=FontSettings("Segoe UI", 9.5, True),
        table_font_size=12,
        breakdown_font_size=11,
        final_calc_font_size=18,
    )

    controller.apply_state(state)

    assert calls == [
        ("table", 12),
        ("breakdown", 11),
        ("final", 18),
    ]
    assert _stored(settings) == {
        "ui/font_family": "Segoe UI",
        "ui/row_density": "compact",
        "ui/alternating_rows": True,
        "font/family": "Segoe UI",
        "font/size_float": 9.5,
        "font/bold": True,
        "ui/table_font_size": 12,
        "ui/breakdown_font_size": 11,
        "ui/final_calc_font_size": 18,
    }


def test_rejected_runtime_value_does_not_persist_appearance_settings(
    make_settings,
) -> None:
    settings = make_settings({"ui/row_density": "comfortable"})
    calls: list[tuple[str, object]] = []
    controller = SettingsAppearanceController(
        settings,
        _recording_actions(calls, rejected="breakdown"),
    )

    with pytest.raises(RuntimeError, match="breakdown font size"):
        controller.apply_state(AppearanceSettingsState())

    assert _stored(settings) == {"ui/row_density": "comfortable"}
    assert [label for label, _value in calls] == ["table", "breakdown"]


def test_validation_runs_before_runtime_or_persistence_changes(make_settings) -> None:
    settings = make_settings()
    calls: list[tuple[str, object]] = []
    controller = SettingsAppearanceController(
        settings,
        _recording_actions(calls),
    )
    invalid_state = AppearanceSettingsState(table_font_size=20)

    with pytest.raises(ValueError, match="Table font size"):
        controller.apply_state(invalid_state)

    assert not calls
    assert not _stored(settings)
