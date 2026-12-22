from __future__ import annotations

import pytest

from silverestimate.services import settings_service


class _WindowStub:
    def __init__(self, *, geometry_result=False, state_result=False):
        self.geometry_result = geometry_result
        self.state_result = state_result
        self.geometry_calls = []
        self.state_calls = []

    def restoreGeometry(self, value):
        self.geometry_calls.append(value)
        return self.geometry_result

    def restoreState(self, value):
        self.state_calls.append(value)
        return self.state_result


@pytest.mark.parametrize(
    "stored, geometry_result, state_result, restored, state_calls",
    [
        pytest.param(
            {"ui/main_geometry": b"bad-bytes", "ui/main_state": b"bad-state"},
            False,
            False,
            False,
            [b"bad-state"],
            id="neither-restores",
        ),
        pytest.param(
            {"ui/main_geometry": b"ok-geometry"},
            True,
            False,
            True,
            [],
            id="geometry-restores",
        ),
        pytest.param(
            {"ui/main_geometry": b"bad-geometry", "ui/main_state": b"ok-state"},
            False,
            True,
            True,
            [b"ok-state"],
            id="state-restores",
        ),
    ],
)
def test_restore_geometry_reports_whether_anything_was_restored(
    monkeypatch,
    make_settings,
    stored,
    geometry_result,
    state_result,
    restored,
    state_calls,
):
    settings = make_settings(stored)
    monkeypatch.setattr(settings_service, "get_app_settings", lambda: settings)
    service = settings_service.SettingsService()
    window = _WindowStub(geometry_result=geometry_result, state_result=state_result)

    assert service.restore_geometry(window) is restored
    assert window.geometry_calls == [stored["ui/main_geometry"]]
    assert window.state_calls == state_calls
