"""Controller coordinating the verified DDA rate stream with the main UI."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QDateTime, QLocale, QObject, QTimer

from silverestimate.infrastructure.settings import (
    SettingsKey,
    SettingsReader,
    as_settings_reader,
    get_app_settings,
)
from silverestimate.services.dda_rate_fetcher import DdaRateSnapshot
from silverestimate.services.dda_rate_stream import DdaRateStream

LiveRateWidgetGetter = Callable[[], object | None]
StatusCallback = Callable[[str, int, str], None]


class LiveRateController(QObject):
    """Own live-rate presentation state without duplicating network transports."""

    def __init__(
        self,
        *,
        parent: QObject,
        widget_getter: LiveRateWidgetGetter,
        status_callback: StatusCallback | None,
        logger: logging.Logger | None = None,
        stream_factory: Callable[..., DdaRateStream] = DdaRateStream,
        settings_provider: Callable[[], SettingsReader] = get_app_settings,
        single_shot: Callable[[int, Callable[[], None]], None] = QTimer.singleShot,
    ) -> None:
        super().__init__(parent)
        self._parent = parent
        self._widget_getter = widget_getter
        self._status_callback = status_callback or (lambda *_: None)
        self._logger = logger or logging.getLogger(__name__)
        self._stream_factory = stream_factory
        self._settings_provider = settings_provider
        self._single_shot = single_shot
        self._stream: DdaRateStream | None = None
        self._last_snapshot: DdaRateSnapshot | None = None
        self._last_refresh_at: QDateTime | None = None
        self._last_source: str | None = None
        self._last_error: str | None = None
        # Problems logged since the last real rate; offline retries repeat them.
        self._logged_errors: set[str] = set()
        self._connection_state = "idle"
        self._manual_refresh = False
        self._ui_enabled = True

    def presentation_status(self) -> tuple[str, str]:
        """Expose the current display without starting another rate transport."""
        widget = self._widget_getter()
        value = getattr(widget, "live_rate_value_label", None)
        meta = getattr(widget, "live_rate_meta_label", None)
        return (
            value.text() if value is not None else "Not updated",
            " · ".join(
                part
                for part in (
                    meta.text() if meta is not None else "",
                    self._connection_state,
                )
                if part
            ),
        )

    def initialize(self) -> None:
        self.apply_settings()

    def shutdown(self) -> None:
        try:
            self._stop_stream()
        except Exception as exc:
            self._logger.debug("Failed to stop live-rate stream: %s", exc)

    def apply_settings(self) -> None:
        """Keep the rate up to date while it is shown, and stop when it is hidden."""
        try:
            if self._apply_visibility():
                self._start_stream()
            else:
                self._stop_stream()
        except Exception as exc:
            self._logger.warning(
                "Unable to apply DDA live-rate settings: %s", exc, exc_info=True
            )

    def _apply_visibility(self) -> bool:
        show_ui = self._is_enabled()
        self._ui_enabled = show_ui
        widget = self._widget_getter()
        if not widget:
            return show_ui
        components = (
            getattr(widget, "live_rate_value_label", None),
            getattr(widget, "live_rate_meta_label", None),
            getattr(widget, "refresh_rate_button", None),
        )
        for component in components:
            if component is None:
                continue
            try:
                component.setVisible(show_ui)
            except Exception as exc:
                self._logger.debug(
                    "Failed to update live-rate component visibility: %s", exc
                )
        label = getattr(widget, "live_rate_value_label", None)
        meta = getattr(widget, "live_rate_meta_label", None)
        if label is not None:
            try:
                if not show_ui:
                    label.setText("-")
                elif label.text() in {"", "-"}:
                    label.setText("Loading…")
            except Exception as exc:
                self._logger.debug("Failed to update live-rate label: %s", exc)
        if meta is not None:
            try:
                if not show_ui:
                    meta.setText("--:--")
                elif self._last_snapshot is None:
                    meta.setText("Not updated")
            except Exception as exc:
                self._logger.debug("Failed to update live-rate metadata: %s", exc)
        return show_ui

    def refresh_now(self) -> None:
        if not self._ui_enabled:
            return
        self._manual_refresh = True
        try:
            if self._stream is None:
                self._start_stream()
            elif self._is_enabled():
                self._stream.request_refresh()
            self._status_callback("Refreshing live rate.", 1500, "info")
            return
        except Exception as exc:
            self._logger.warning("DDA live-rate refresh failed: %s", exc, exc_info=True)
        self._fallback_refresh()

    def _start_stream(self) -> None:
        """Open a fresh DDA stream unless live rates are off or one is open."""
        if self._stream is not None or not self._is_enabled():
            return
        stream = self._stream_factory(logger=self._logger, parent=self)
        stream.rate_received.connect(self._handle_rate_updated)
        stream.feed_status_received.connect(self._handle_feed_status)
        stream.connection_state_changed.connect(self._handle_connection_state)
        stream.stream_error.connect(self._handle_stream_error)
        self._stream = stream
        stream.start()

    def _stop_stream(self) -> None:
        """Stop and discard the stream; a later start gets a new one."""
        stream, self._stream = self._stream, None
        if stream is None:
            return
        stream.stop()
        for signal in (
            stream.rate_received,
            stream.feed_status_received,
            stream.connection_state_changed,
            stream.stream_error,
        ):
            with contextlib.suppress(TypeError, RuntimeError):
                signal.disconnect()
        stream.deleteLater()

    def _fallback_refresh(self) -> None:
        # Never call back into the entry widget here: its refresh button routes
        # to this controller, so doing so would recurse until RecursionError.
        self._manual_refresh = False
        self._status_callback("Live rate refresh unavailable", 3000, "warning")

    def _handle_rate_updated(self, snapshot: object) -> None:
        if not isinstance(snapshot, DdaRateSnapshot):
            self._handle_stream_error("DDA stream emitted an invalid snapshot.")
            return
        self._single_shot(0, lambda: self._show_new_rate(snapshot))

    def _show_new_rate(self, snapshot: DdaRateSnapshot) -> None:
        if snapshot.transport != "cache":
            self._last_error = None
            self._logged_errors.clear()
        self._update_display(snapshot)
        # Only a rate that was just fetched counts as a successful refresh.
        if self._manual_refresh and snapshot.transport != "cache":
            self._manual_refresh = False
            self._status_callback("Live rate updated", 2000, "info")

    def _handle_feed_status(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        market_state = payload.get("marketState")
        if isinstance(market_state, dict) and self._last_snapshot is not None:
            snapshot = replace(self._last_snapshot, market_state=dict(market_state))
            self._single_shot(0, lambda: self._update_display(snapshot))

    def _handle_connection_state(self, state: str) -> None:
        self._connection_state = str(state)
        if self._last_snapshot is not None:
            snapshot = self._last_snapshot
            self._single_shot(0, lambda: self._update_display(snapshot))

    def _handle_stream_error(self, message: str) -> None:
        self._last_error = str(message)
        if self._last_error not in self._logged_errors:
            self._logged_errors.add(self._last_error)
            self._logger.warning("DDA live-rate stream: %s", message)
        if self._last_snapshot is None:
            widget = self._widget_getter()
            label = getattr(widget, "live_rate_value_label", None) if widget else None
            meta = getattr(widget, "live_rate_meta_label", None) if widget else None
            if label is not None:
                label.setText("Unavailable")
            if meta is not None:
                meta.setText("Retry")
        if self._manual_refresh:
            self._manual_refresh = False
            self._status_callback(
                "Live rate unavailable"
                if self._last_snapshot is None
                else "Live rate not refreshed. Showing the last one received.",
                3000,
                "warning",
            )

    def _update_display(self, snapshot: DdaRateSnapshot) -> None:
        widget = self._widget_getter()
        label = getattr(widget, "live_rate_value_label", None) if widget else None
        if label is None:
            return
        try:
            gram_rate = snapshot.final_rate / 1000.0
            display_value = QLocale.system().toCurrencyString(gram_rate)
        except Exception:
            display_value = f"₹ {snapshot.final_rate / 1000.0:.2f}"
        label.setText(f"{display_value} /g")

        source = {
            "https": "DDA HTTPS",
            "sse": "DDA SSE",
            "cache": "Cached DDA",
        }[snapshot.transport]
        stale = self._connection_state in {
            "disconnected",
            "offline-stale",
            "reconnecting",
        }
        server_local = snapshot.server_time.astimezone()
        received_local = snapshot.received_at.astimezone()
        market_label = "Market status unavailable"
        if snapshot.market_state:
            market_label = str(
                snapshot.market_state.get("label")
                or snapshot.market_state.get("code")
                or market_label
            )
        tooltip_rows = [
            f"Source: {source}",
            f"Item ID: {snapshot.item_id}",
            f"Customer finalRate: {snapshot.final_rate:g} {snapshot.unit}",
            f"Sequence: {snapshot.sequence}",
            f"Server time: {server_local:%Y-%m-%d %H:%M:%S %Z}",
            f"Received: {received_local:%Y-%m-%d %H:%M:%S %Z}",
            f"Market: {market_label}",
            f"Connection: {self._connection_state}",
        ]
        if stale:
            tooltip_rows.append("Offline/stale: retaining the last verified rate")
        if self._last_error:
            tooltip_rows.append(f"Last transport error: {self._last_error}")
        label.setToolTip("\n".join(tooltip_rows))

        meta_text = f"{server_local:%H:%M}{'*' if stale else ''}"
        meta = getattr(widget, "live_rate_meta_label", None) if widget else None
        if meta is not None:
            meta.setText(meta_text)
            meta.setToolTip(
                "Last verified DDA server time"
                + (" — offline/stale" if stale else " — live")
            )
        self._last_snapshot = snapshot
        self._last_refresh_at = QDateTime.currentDateTime()
        self._last_source = source

    def _is_enabled(self) -> bool:
        try:
            settings = as_settings_reader(self._settings_provider())
            return settings.get_bool(SettingsKey.RATES_LIVE_ENABLED, True)
        except Exception as exc:
            self._logger.debug("Using default DDA live-rate settings: %s", exc)
            return True


__all__ = ["LiveRateController"]
