"""Generate a separate list in one transaction without assignment dialogs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from .silver_bar_optimization import BarSelection, find_optimal_combination

if TYPE_CHECKING:
    from .silver_bar_management import SilverBarWidget


class SilverBarOptimizationController:
    def __init__(self, host: SilverBarWidget) -> None:
        self.host = host

    def generate_optimal_list(self, dialog_cls) -> None:
        dialog = dialog_cls(self.host)
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            dialog.deleteLater()
        if not accepted:
            return
        try:
            found = self._choose_bars(dialog)
            if not found.bars:
                self.host.set_status(
                    "No combination of available bars fits this range."
                    if found.complete
                    else "There are too many combinations to check for this range. "
                    "Try a wider range."
                )
                return
            if self.host.accept_change(
                lambda: self.host.db_manager.add_bars_to_list(
                    [bar["bar_id"] for bar in found.bars], note=dialog.list_name
                )
            ):
                self.host.weight_search_edit.clear()
                self.host.set_status(
                    "Optimal list created · Saved automatically."
                    if found.complete
                    else "List created · Saved automatically. It fits the range, but "
                    "there were too many combinations to check them all."
                )
                self.host.focus_weight()
        except Exception as exc:
            self.host.logger.exception("Optimal-list generation failed")
            self.host.set_status(f"Could not generate list: {exc}", error=True)

    def _choose_bars(self, dialog) -> BarSelection:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return find_optimal_combination(
                self.host.db_manager.get_silver_bars(
                    status="In Stock", unassigned_only=True
                ),
                dialog.min_target,
                dialog.max_target,
                dialog.optimization_type,
            )
        finally:
            QApplication.restoreOverrideCursor()
