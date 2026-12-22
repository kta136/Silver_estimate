"""Cancellable prefix searches and whole-list reads with stale-result guards."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Callable

from PySide6.QtCore import QTimer

from silverestimate.domain.silver_bar_workspace import normalize_weight_prefix
from silverestimate.infrastructure.latest_request_runner import LatestRequestRunner
from silverestimate.persistence.silver_bar_query_repository import (
    SilverBarsSnapshotRepository,
)

from .display_formatting import count_label

if TYPE_CHECKING:
    from .silver_bar_management import SilverBarWidget


# What the weight box says about the list beside it, so the two never disagree.
SHOWING_BARS_PLACEHOLDER = "Showing all bars. Type a weight, e.g. 40"
HIDDEN_BARS_PLACEHOLDER = "Bars hidden. Type a weight, or press Ctrl+F"


def _search(
    request: tuple[Callable, str], cancel: threading.Event
) -> tuple[str, list[dict[str, Any]]]:
    factory, prefix = request
    repo = SilverBarsSnapshotRepository(factory, cancel_event=cancel)
    return prefix, repo.search_weight_prefix(prefix)


def _load_list(request: tuple[Callable, int], cancel: threading.Event):
    factory, list_id = request
    return SilverBarsSnapshotRepository(factory, cancel_event=cancel).get_list_snapshot(
        list_id
    )


class SilverBarLoadController:
    def __init__(self, host: SilverBarWidget) -> None:
        self.host = host
        self.timer = QTimer(host)
        self.timer.setSingleShot(True)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.search)
        self.search_runner = LatestRequestRunner(
            _search, host, name="bar-weight-search"
        )
        self.list_runner = LatestRequestRunner(_load_list, host, name="bar-list-reader")
        self.search_runner.result.connect(self._search_ready)
        self.search_runner.failed.connect(self._search_failed)
        self.list_runner.result.connect(self._list_ready)
        self.list_runner.failed.connect(self._list_failed)
        self.prefix: str | None = None
        self.dismissed = True
        self.announce_results = True
        self.ready_prefix: str | None = None
        self.pending_add = False
        self.loading = False
        self.shutdown_called = False

    def cancel_search(self, *, dismiss: bool = True) -> None:
        self.timer.stop()
        self.search_runner.cancel()
        self.ready_prefix = None
        self.pending_add = False
        self.loading = False
        self.dismissed = dismiss
        self.host.suggestions_panel.hide()
        self.host.set_available_count("")
        if dismiss:
            self.host.set_available_message(
                "Available bars hidden",
                "Press Ctrl+F or click the weight box to show them again.",
            )
            self.host.weight_search_edit.setPlaceholderText(HIDDEN_BARS_PLACEHOLDER)

    def schedule_search(self, text: str, *, announce: bool = True) -> None:
        self.cancel_search()
        self.host.suggestions_model.clear_rows()
        self.prefix = None
        if self.shutdown_called or not self.host.editable:
            return
        try:
            self.prefix = normalize_weight_prefix(text) if text.strip() else ""
        except ValueError as exc:
            self.host.set_status(str(exc), error=True)
            return
        self.dismissed = False
        self.announce_results = announce
        self.host.weight_search_edit.setPlaceholderText(SHOWING_BARS_PLACEHOLDER)
        self.host.set_available_message(
            f"Finding bars that start with {self.prefix}…"
            if self.prefix
            else "Loading available bars…"
        )
        if announce:
            self.host.set_status(
                "Finding matching bars…" if self.prefix else "Loading available bars…"
            )
        self.timer.start()

    def search(self) -> None:
        if (
            self.shutdown_called
            or self.prefix is None
            or self.dismissed
            or not self.host.editable
        ):
            return
        self.timer.stop()
        self.loading = True
        self.search_runner.submit(
            (self.host.db_manager.open_read_connection, self.prefix)
        )

    def enter(self) -> None:
        if self.prefix is None or self.dismissed or not self.host.editable:
            return
        if self.ready_prefix == self.prefix and not self.loading:
            self.host.add_current_match()
        elif self.prefix:
            # Fast typed Enter may wait for its exact query. Blank browsing only
            # adds a visible selection, never an unseen result arriving later.
            self.pending_add = True
            if self.timer.isActive() or not self.loading:
                self.search()
        elif not self.loading:
            self.search()

    def _search_ready(self, generation: int, value: Any) -> None:
        if (
            generation != self.search_runner.generation
            or self.dismissed
            or not self.host.editable
        ):
            return
        prefix, bars = value
        if prefix != self.prefix:
            return
        self.loading = False
        self.ready_prefix = prefix
        self.host.suggestions_model.set_rows(bars)
        count = len(bars)
        self.host.suggestions_panel.setVisible(count > 0)
        noun = "matching" if prefix else "available"
        if prefix:
            counted = count_label(count, "match", "matches")
        else:
            counted = f"{count} available"
        self.host.set_available_count(counted if count else "")
        if not count and prefix:
            self.host.set_available_message(
                f"No available bar starts with {prefix}",
                "Bars already in a list or issued are not shown here. "
                "Look them up in History if you need them.",
                actions=True,
            )
        elif not count:
            self.host.set_available_message(
                "No available bars",
                "Every bar is in a list or has been issued. New bars appear here "
                "when estimates with silver bars are saved.",
            )
        if count:
            self.host.suggestions_table.selectRow(0)
            self.host.suggestions_table.scrollTo(
                self.host.suggestions_table.currentIndex()
            )
            if self.announce_results:
                self.host.set_status(
                    f"{count} {noun} {'bar' if count == 1 else 'bars'} · "
                    "Enter adds the highlighted bar."
                )
        elif self.announce_results or not self.host.status_label.property("error"):
            self.host.set_status(
                "No available bars match this weight. Try different digits."
                if prefix
                else "No available bars."
            )
        if self.pending_add:
            self.pending_add = False
            if count:
                self.host.add_current_match()

    def _search_failed(self, generation: int, error: Any) -> None:
        if generation == self.search_runner.generation:
            self.loading = False
            self.pending_add = False
            self.ready_prefix = None
            self.host.suggestions_panel.hide()
            self.host.set_available_message(
                "Could not load available bars", f"{error}. Ctrl+F retries."
            )
            self.host.set_status(
                f"Could not find bars: {error}. Ctrl+F retries.", error=True
            )

    def move_match(self, step: int) -> None:
        if self.dismissed or self.prefix is None or self.ready_prefix != self.prefix:
            return
        row = self.host.suggestions_table.currentIndex().row()
        count = self.host.suggestions_model.rowCount()
        self.host.suggestions_table.selectRow(max(0, min(count - 1, row + step)))
        self.host.suggestions_table.scrollTo(self.host.suggestions_table.currentIndex())

    def load_list(self, list_id: int) -> None:
        self.cancel_search()
        self.host._loading_list = True
        self.host.current_list_id = list_id
        self.host._update_actions()
        self.host.set_status("Loading saved list…")
        self.list_runner.submit((self.host.db_manager.open_read_connection, list_id))

    def _list_ready(self, generation: int, snapshot: Any) -> None:
        if (
            generation == self.list_runner.generation
            and snapshot.list_id == self.host.current_list_id
        ):
            self.host.apply_snapshot(snapshot)
            self.host.focus_weight()
            self.host.set_status(
                "List opened. Changes save automatically."
                if not snapshot.issued
                else "Issued list · Read only. Ctrl+R reopens it for editing."
            )

    def _list_failed(self, generation: int, error: Any) -> None:
        if generation == self.list_runner.generation:
            self.host.create_new_list()
            self.host.set_status(f"Could not open list: {error}", error=True)

    def shutdown(self) -> None:
        self.shutdown_called = True
        self.timer.stop()
        self.search_runner.shutdown()
        self.list_runner.shutdown()
