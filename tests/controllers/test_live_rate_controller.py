import logging
import types
from datetime import datetime, timezone

import pytest
from PySide6.QtCore import QObject

import silverestimate.controllers.live_rate_controller as live_rate_module
from silverestimate.controllers.live_rate_controller import LiveRateController
from silverestimate.services.dda_rate_fetcher import (
    DDA_AGRA_MOHAR_ITEM_ID,
    DdaRateSnapshot,
)


class _Signal:
    def __init__(self):
        self._callbacks = []

    def connect(self, callback):
        self._callbacks.append(callback)

    def emit(self, *args):
        for callback in list(self._callbacks):
            callback(*args)

    def disconnect(self):
        self._callbacks.clear()


class _StreamStub:
    def __init__(self):
        self.rate_received = _Signal()
        self.feed_status_received = _Signal()
        self.connection_state_changed = _Signal()
        self.stream_error = _Signal()
        self.start_calls = 0
        self.stop_calls = 0
        self.refresh_calls = 0
        self.raise_on_refresh = False
        self.deleted = False

    def start(self):
        self.start_calls += 1

    def stop(self):
        self.stop_calls += 1

    def request_refresh(self):
        self.refresh_calls += 1
        if self.raise_on_refresh:
            raise RuntimeError("refresh boom")

    def deleteLater(self):
        self.deleted = True


class _LabelStub:
    def __init__(self, text=""):
        self.visible = True
        self._text = text
        self.tooltip = ""

    def setVisible(self, visible):
        self.visible = bool(visible)

    def setText(self, text):
        self._text = str(text)

    def text(self):
        return self._text

    def setToolTip(self, text):
        self.tooltip = str(text)


class _WidgetStub:
    def __init__(self):
        self.live_rate_value_label = _LabelStub("-")
        self.live_rate_meta_label = _LabelStub("")
        self.refresh_rate_button = _LabelStub()
        self.refresh_calls = 0

    def refresh_silver_rate(self):
        self.refresh_calls += 1


def _snapshot(*, transport="sse", final_rate=125000):
    now = datetime(2026, 7, 15, 8, 30, tzinfo=timezone.utc)
    return DdaRateSnapshot(
        item_id=DDA_AGRA_MOHAR_ITEM_ID,
        final_rate=final_rate,
        unit="PER_KG",
        sequence=51,
        received_at=now,
        server_time=now,
        market_state={"code": "open_live", "label": "Market open"},
        transport=transport,
    )


@pytest.fixture
def build_controller(make_settings):
    def build(*, settings, stream=None, widget=None, status=None, single_shot=None):
        stream = stream or _StreamStub()
        status = status if status is not None else []
        stored = make_settings(settings)

        controller = LiveRateController(
            parent=QObject(),
            widget_getter=lambda: widget,
            status_callback=lambda *args: status.append(args),
            logger=logging.getLogger("test.live_rate_controller"),
            stream_factory=lambda **_kwargs: stream,
            settings_provider=lambda: stored,
            single_shot=single_shot or (lambda _delay, callback: callback()),
        )
        return controller, stream, status

    return build


def test_apply_visibility_settings_hides_rate_widgets_when_disabled(build_controller):
    widget = _WidgetStub()
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": False}, widget=widget
    )

    assert controller._apply_visibility() is False
    assert widget.live_rate_value_label.visible is False
    assert widget.live_rate_meta_label.visible is False
    assert widget.refresh_rate_button.visible is False
    assert widget.live_rate_value_label.text() == "-"
    assert widget.live_rate_meta_label.text() == "--:--"


def test_initialize_fetches_the_rate_once(build_controller):
    controller, stream, _ = build_controller(
        settings={"rates/live_enabled": True}, widget=_WidgetStub()
    )

    controller.initialize()

    assert stream.start_calls == 1
    assert stream.refresh_calls == 0


def test_the_rate_follows_the_show_setting_and_ignores_the_removed_one(
    make_settings, build_controller
):
    settings = {"rates/live_enabled": True, "rates/auto_refresh_enabled": False}
    controller, stream, _ = build_controller(settings=settings, widget=_WidgetStub())

    controller.apply_settings()
    controller.apply_settings()
    assert (stream.start_calls, stream.stop_calls) == (1, 0)

    settings["rates/live_enabled"] = False
    controller._settings_provider = lambda: make_settings(settings)
    controller.apply_settings()
    assert stream.stop_calls == 1
    assert stream.deleted is True
    assert controller._stream is None


def test_refresh_now_reuses_the_running_stream_and_reports_status(build_controller):
    controller, stream, status = build_controller(
        settings={"rates/live_enabled": True}, widget=_WidgetStub()
    )
    controller._stream = stream

    controller.refresh_now()

    assert stream.refresh_calls == 1
    assert stream.start_calls == 0
    assert status[-1] == ("Refreshing live rate.", 1500, "info")


def test_refresh_now_starts_a_stream_when_none_is_running(build_controller):
    controller, stream, status = build_controller(
        settings={"rates/live_enabled": True}, widget=_WidgetStub()
    )

    controller.refresh_now()

    assert stream.start_calls == 1
    assert stream.refresh_calls == 0
    assert controller._stream is stream
    assert status[-1] == ("Refreshing live rate.", 1500, "info")


def test_disabled_setting_prevents_stream_creation(build_controller):
    created = []
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": False}, widget=_WidgetStub()
    )
    controller._stream_factory = lambda **_kwargs: created.append(1)

    controller._start_stream()

    assert created == []
    assert controller._stream is None


def test_a_stopped_stream_is_replaced_by_a_fresh_one(build_controller):
    created = []
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": True}, widget=_WidgetStub()
    )

    def factory(**_kwargs):
        created.append(_StreamStub())
        return created[-1]

    controller._stream_factory = factory
    controller._start_stream()
    controller._start_stream()
    created[0].connection_state_changed.emit("connected")
    assert controller._connection_state == "connected"

    controller._stop_stream()
    controller._stop_stream()
    created[0].connection_state_changed.emit("reconnecting")
    controller._start_stream()

    assert len(created) == 2
    assert (created[0].start_calls, created[0].stop_calls) == (1, 1)
    assert created[0].deleted is True
    # The discarded stream can no longer reach the controller.
    assert controller._connection_state == "connected"
    assert controller._stream is created[1]


def test_refresh_failure_does_not_call_back_into_widget(build_controller):
    widget = _WidgetStub()
    controller, stream, status = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )
    controller._stream = stream
    stream.raise_on_refresh = True

    controller.refresh_now()

    assert widget.refresh_calls == 0
    assert status[-1] == ("Live rate refresh unavailable", 3000, "warning")
    assert controller._manual_refresh is False


def test_display_uses_final_rate_item_id_and_sse_source(build_controller):
    widget = _WidgetStub()
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )

    controller._handle_connection_state("connected")
    controller._update_display(_snapshot())

    assert widget.live_rate_value_label.text().endswith(" /g")
    assert "Source: DDA SSE" in widget.live_rate_value_label.tooltip
    assert f"Item ID: {DDA_AGRA_MOHAR_ITEM_ID}" in widget.live_rate_value_label.tooltip
    assert "Customer finalRate: 125000 PER_KG" in widget.live_rate_value_label.tooltip
    assert "Market: Market open" in widget.live_rate_value_label.tooltip
    assert len(widget.live_rate_meta_label.text()) == 5
    assert ":" in widget.live_rate_meta_label.text()
    assert controller._last_source == "DDA SSE"


def test_disconnected_state_retains_rate_and_marks_timestamp_stale(build_controller):
    widget = _WidgetStub()
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )
    controller._update_display(_snapshot(transport="cache"))
    original = widget.live_rate_value_label.text()

    controller._handle_connection_state("offline-stale")

    assert widget.live_rate_value_label.text() == original
    assert widget.live_rate_meta_label.text().endswith("*")
    assert "offline/stale" in widget.live_rate_value_label.tooltip.lower()
    assert "Source: Cached DDA" in widget.live_rate_value_label.tooltip


def test_feed_status_updates_market_label_without_changing_rate(build_controller):
    widget = _WidgetStub()
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )
    controller._update_display(_snapshot())

    controller._handle_feed_status(
        {"marketState": {"code": "closed", "label": "Market closed"}}
    )

    assert "Market: Market closed" in widget.live_rate_value_label.tooltip


def test_only_a_newly_fetched_rate_reports_a_successful_refresh(build_controller):
    controller, stream, status = build_controller(
        settings={"rates/live_enabled": True}, widget=_WidgetStub()
    )
    controller.initialize()
    stream.rate_received.emit(_snapshot())
    controller.refresh_now()
    status.clear()

    stream.connection_state_changed.emit("connecting")
    stream.feed_status_received.emit({"marketState": {"code": "closed"}})
    stream.rate_received.emit(_snapshot(transport="cache"))
    assert status == []

    stream.rate_received.emit(_snapshot(transport="https"))
    assert status == [("Live rate updated", 2000, "info")]


def test_a_failed_refresh_says_the_last_rate_is_still_shown(build_controller):
    widget = _WidgetStub()
    controller, stream, status = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )
    controller.initialize()
    stream.rate_received.emit(_snapshot())
    shown = widget.live_rate_value_label.text()
    controller.refresh_now()
    status.clear()

    stream.stream_error.emit("server error")
    stream.connection_state_changed.emit("connecting")

    assert status == [
        (
            "Live rate not refreshed. Showing the last one received.",
            3000,
            "warning",
        )
    ]
    assert widget.live_rate_value_label.text() == shown


def test_offline_start_says_so_and_logs_each_problem_once(caplog, build_controller):
    widget = _WidgetStub()
    controller, stream, status = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )
    controller.initialize()
    with caplog.at_level(logging.WARNING, logger="test.live_rate_controller"):
        for _ in range(3):
            stream.stream_error.emit("no network")
        assert len(caplog.records) == 1
        stream.rate_received.emit(_snapshot())
        stream.stream_error.emit("no network")
    assert len(caplog.records) == 2
    assert status == []


def test_shutdown_stops_the_stream_and_clears_reference(build_controller):
    controller, stream, _ = build_controller(
        settings={"rates/live_enabled": True}, widget=_WidgetStub()
    )
    controller._stream = stream

    controller.shutdown()

    assert stream.stop_calls == 1
    assert controller._stream is None


def test_visibility_and_initialize_handle_missing_or_faulty_widgets(build_controller):
    scheduled = []
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": False},
        widget=None,
        single_shot=lambda *args: scheduled.append(args),
    )
    controller.initialize()
    assert scheduled == []

    class FaultyLabel(_LabelStub):
        def setVisible(self, _visible):
            raise RuntimeError("visibility")

        def setText(self, _text):
            raise RuntimeError("text")

    widget = types.SimpleNamespace(
        live_rate_value_label=FaultyLabel("-"),
        live_rate_meta_label=FaultyLabel(""),
        refresh_rate_button=None,
    )
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )
    assert controller._apply_visibility() is True


def test_stream_start_stop_and_shutdown_failures_are_contained(build_controller):
    stream = _StreamStub()
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": True},
        stream=stream,
        widget=_WidgetStub(),
    )
    stream.stop = lambda: (_ for _ in ()).throw(RuntimeError("stop"))
    stream.start = lambda: (_ for _ in ()).throw(RuntimeError("start"))
    controller.apply_settings()

    controller._stream = stream
    controller.shutdown()
    assert controller._stream is None
    controller.shutdown()

    unavailable, _, _ = build_controller(
        settings={"rates/live_enabled": True},
        widget=_WidgetStub(),
    )
    unavailable._stream_factory = lambda **_kwargs: (_ for _ in ()).throw(
        RuntimeError("factory")
    )
    unavailable.apply_settings()
    assert unavailable._stream is None


def test_refresh_disabled_and_fallback_error_paths(build_controller):
    widget = _WidgetStub()
    controller, stream, status = build_controller(
        settings={"rates/live_enabled": False}, widget=widget
    )
    controller._apply_visibility()
    controller.refresh_now()
    assert stream.refresh_calls == 0
    assert stream.start_calls == 0

    controller, _, status = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )
    controller._stream_factory = lambda **_kwargs: (_ for _ in ()).throw(
        RuntimeError("unavailable")
    )
    controller.refresh_now()
    assert widget.refresh_calls == 0
    assert status[-1] == ("Live rate refresh unavailable", 3000, "warning")
    assert controller._manual_refresh is False


def test_signal_validation_and_display_without_label(build_controller):
    controller, _, status = build_controller(
        settings={"rates/live_enabled": True}, widget=types.SimpleNamespace()
    )
    controller._manual_refresh = True
    controller._handle_rate_updated(object())
    assert status[-1] == ("Live rate unavailable", 3000, "warning")
    assert controller._last_error is not None
    assert controller._manual_refresh is False

    controller._handle_feed_status("invalid")
    controller._handle_feed_status({"marketState": {"code": "closed"}})
    controller._handle_connection_state("disconnected")
    controller._update_display(_snapshot())


def test_display_https_without_meta_and_typed_settings_fallback(
    make_settings, build_controller
):
    widget = types.SimpleNamespace(live_rate_value_label=_LabelStub())
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )
    controller._connection_state = "reconnecting"
    controller._last_error = "offline"
    snapshot = _snapshot(transport="https")
    snapshot = DdaRateSnapshot(
        item_id=snapshot.item_id,
        final_rate=snapshot.final_rate,
        unit=snapshot.unit,
        sequence=snapshot.sequence,
        received_at=snapshot.received_at,
        server_time=snapshot.server_time,
        market_state={"code": "closed"},
        transport=snapshot.transport,
    )
    controller._update_display(snapshot)
    assert "Source: DDA HTTPS" in widget.live_rate_value_label.tooltip
    assert "Market: closed" in widget.live_rate_value_label.tooltip
    assert "Last transport error: offline" in widget.live_rate_value_label.tooltip

    controller._settings_provider = lambda: make_settings({"rates/live_enabled": "off"})
    assert controller._is_enabled() is False

    controller._settings_provider = lambda: (_ for _ in ()).throw(
        RuntimeError("settings")
    )
    assert controller._is_enabled() is True


def test_valid_worker_signal_and_currency_fallback(monkeypatch, build_controller):
    widget = _WidgetStub()
    controller, _, _ = build_controller(
        settings={"rates/live_enabled": True}, widget=widget
    )
    controller._handle_rate_updated(_snapshot())
    assert controller._last_snapshot is not None

    monkeypatch.setattr(
        live_rate_module.QLocale,
        "system",
        lambda: (_ for _ in ()).throw(RuntimeError("locale unavailable")),
    )
    controller._update_display(_snapshot(final_rate=123456))
    assert widget.live_rate_value_label.text() == "₹ 123.46 /g"
