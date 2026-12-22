"""Print a stable list, issue it on success, and start the next list."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

from silverestimate.domain.silver_bar_workspace import BarListSnapshot
from silverestimate.persistence.errors import RefusedError, StorageError

from .print_manager import PrintManager, PrintOutputOutcome

if TYPE_CHECKING:
    from .silver_bar_management import SilverBarWidget


class SilverBarListPrintController:
    def __init__(self, host: SilverBarWidget) -> None:
        self.host = host
        self.printed: BarListSnapshot | None = None

    def invalidate(self) -> None:
        self.printed = None

    def print_selected_list(self, *, preview: bool = False) -> None:
        h = self.host
        if h.current_list_id is None or h._busy or h._loading_list:
            return
        try:
            snapshot = h.db_manager.get_silver_bar_list_snapshot(h.current_list_id)
            if not snapshot.bars:
                h.set_status("Add bars before printing.")
                return
            h.apply_snapshot(snapshot)
            if (
                self.printed
                and self.printed.signature == snapshot.signature
                and not preview
            ):
                self.complete_issue()
                return
            self.invalidate()
            h._busy = True
            h._load_controller.cancel_search()
            h._update_actions()
            manager = PrintManager()
            payload = manager.bar_list_payload(snapshot.details, snapshot.bars)
            outcome = (
                manager.show_preview(payload, h)
                if preview
                else manager.quick_print(payload)
            )
        except Exception as exc:
            h._busy = False
            h._update_actions()
            h.set_status(f"Printing failed: {exc}", error=True)
            self._restore_focus()
            return
        self._finish(outcome, snapshot)

    def _finish(self, outcome: PrintOutputOutcome, snapshot: BarListSnapshot) -> None:
        h = self.host
        h._busy = False
        if not outcome.succeeded:
            h.set_status(
                outcome.message or "No print was submitted. The list is unchanged.",
                error=not outcome.cancelled,
            )
        elif snapshot.issued:
            h.set_status("Issued list reprinted.")
        else:
            self.printed = snapshot
            h._update_actions()
            self.complete_issue()
        h._update_actions()
        self._restore_focus()
        QTimer.singleShot(0, self._restore_focus)

    def _restore_focus(self) -> None:
        if not self.host._closed and self.host.isVisible() and not self.host._busy:
            self.host.activateWindow()
            self.host.focus_weight()

    def complete_issue(self) -> None:
        snapshot = self.printed
        h = self.host
        if snapshot is None or not h.editable or h.current_list_id != snapshot.list_id:
            return
        try:
            h.db_manager.issue_printed_list(snapshot.list_id, snapshot.signature)
        except StorageError as exc:
            if isinstance(exc, RefusedError):
                self.invalidate()
            h.set_status(
                f"Printed, but not issued: {exc}"
                + (" Ctrl+I retries without printing again." if self.printed else ""),
                error=True,
            )
            h._update_actions()
            return
        identifier = str(snapshot.details["list_identifier"])
        self.invalidate()
        h.create_new_list()
        h.set_status(f"{identifier} issued. Ready for the next list.")
