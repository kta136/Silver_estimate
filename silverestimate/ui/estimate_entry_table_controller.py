"""Rows, item lookup and cell-to-cell movement in the estimate grid.

Changing a value and moving the cursor are separate. A committed value only
fills in its own row. The cursor moves when the user presses
Enter, Tab, Backspace or an arrow key, or clicks, and the next cell opens at
once, so whatever is typed next belongs to it. The table's current cell is the
only record of where the user is.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication, QDialog
from shiboken6 import isValid

from silverestimate.persistence.errors import StorageError

from .adapters import EstimateTableAdapter
from .estimate_entry_logic.column_specs import (
    is_auto_edit_column,
    navigation_columns,
)
from .estimate_entry_logic.constants import (
    COL_CODE,
    COL_PIECES,
)
from .item_selection_dialog import ItemSelectionDialog

if TYPE_CHECKING:
    from .estimate_entry import EstimateEntryWidget


class EstimateEntryTableController:
    """Handle row management, item lookup and cell navigation."""

    def __init__(self, host: EstimateEntryWidget) -> None:
        self.host = host
        # A typed code no item was chosen for, as (row, code), and whether the
        # user was asked about it by the key press now being handled.
        self._unmatched_code: tuple[int, str] | None = None
        self._just_asked = False
        # Why the code just typed could not be looked up, until that is dealt with.
        self._lookup_failure: str | None = None

    def _get_table_adapter(self) -> EstimateTableAdapter:
        if (
            self.host._table_adapter is None
            or getattr(self.host._table_adapter, "_table", None)
            is not self.host.item_table
        ):
            self.host._table_adapter = EstimateTableAdapter(
                self.host, self.host.item_table
            )
        return self.host._table_adapter

    @staticmethod
    def _qt_object_available(obj: Any) -> bool:
        if obj is None:
            return False
        try:
            return isValid(obj)
        except TypeError:
            return obj is not None
        except RuntimeError:
            return False

    def _is_table_valid(self) -> bool:
        return self._qt_object_available(getattr(self.host, "item_table", None))

    def _table_runtime_available(self) -> bool:
        table = getattr(self.host, "item_table", None)
        if not self._qt_object_available(self.host) or not self._qt_object_available(
            table
        ):
            return False
        model = getattr(table, "_table_model", None)
        return model is not None and self._qt_object_available(model)

    # Rows

    def add_empty_row(self) -> None:
        """Make sure the last row is blank, ready for the next item."""
        if not self._table_runtime_available():
            return
        self._get_table_adapter().add_empty_row()
        self.host.layout_controller.grow_columns_to_content()

    def clear_all_rows(self) -> None:
        self.host.item_table.blockSignals(True)
        try:
            self.host.item_table.clear_rows()
        finally:
            self.host.item_table.blockSignals(False)
        self._unmatched_code = None

    def _on_table_row_delete_requested(self, row: int) -> None:
        if not 0 <= row < self.host.item_table.rowCount():
            return
        if row != self.host.item_table.currentRow():
            self.host.item_table.setCurrentCell(row, COL_CODE)
        self.host.workflow_controller.delete_current_row()

    # Values

    def _on_table_cell_edited(self, row: int, column: int) -> None:
        self.handle_cell_changed(row, column)
        # One value changes several amounts, and an item fills the whole line.
        self.host.layout_controller.grow_columns_to_content()

    def handle_cell_changed(self, row: int, column: int) -> None:
        """Look up a changed code; bring the totals up to date otherwise."""
        if self.host.processing_cell:
            return
        try:
            if column == COL_CODE:
                try:
                    self._look_up_item(row)
                except StorageError as exc:
                    # Never leave a code beside the details of another item.
                    self.host.item_table.get_model().undo_edit()
                    self._lookup_failure = str(exc)
                    self.host._notify(str(exc), 5000, level="error")
                    return
            else:
                self.host.totals_controller.calculate_totals()
        except Exception as exc:
            self.host.logger.error("Error in calculation: %s", exc, exc_info=True)
            self.host._notify(
                f"The totals could not be updated: {exc}", 5000, level="error"
            )
        self.host._mark_unsaved()

    def take_lookup_failure(self) -> str | None:
        """Return, once, why the code just typed was not taken."""
        failure, self._lookup_failure = self._lookup_failure, None
        return failure

    def _look_up_item(self, row: int) -> None:
        self._lookup_failure = None
        self._unmatched_code = None
        code = self._code_text(row)
        if not code:
            self.host.totals_controller.calculate_totals()
            return
        self._just_asked = True
        if not self.fill_from_code(row, code):
            self._unmatched_code = (row, code)

    def fill_from_code(self, row: int, code: str) -> bool:
        """Fill the row from the item with this code, or from the one chosen instead.

        A failed lookup raises StorageError: that is not an unknown code.
        """
        item = self.host.db_manager.get_item_by_code(code) or self._choose_item(code)
        if not item:
            return False
        self._get_table_adapter().populate_row(row, item)
        return True

    def _choose_item(self, code: str) -> Mapping[str, object] | None:
        """Ask which item was meant by a code the catalog does not have."""
        dialog = ItemSelectionDialog(self.host.db_manager, code, parent=self.host)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        chosen: Mapping[str, object] | None = dialog.get_selected_item()
        return chosen

    def _code_text(self, row: int) -> str:
        return self.host.item_table.get_cell_text(row, COL_CODE).strip().upper()

    def _is_code_empty(self, row: int) -> bool:
        return not self._code_text(row)

    # Movement

    def cell_clicked(self, row: int, column: int) -> None:
        if is_auto_edit_column(column):
            self.open_cell(row, column)

    def current_cell_changed(
        self, row: int, column: int, _previous_row: int, _previous_column: int
    ) -> None:
        """Open the cell the keyboard moved to; a click opens its own on release."""
        self._lookup_failure = None
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return
        if is_auto_edit_column(column):
            self.open_cell(row, column)

    def open_cell(self, row: int, column: int) -> bool:
        """Make a cell current and open it for typing now.

        A row without an item code opens at its code instead: nothing else in it
        means anything yet.
        """
        if not self._table_runtime_available() or self.host.processing_cell:
            return False
        table = self.host.item_table
        if not 0 <= row < table.rowCount():
            return False
        if column != COL_CODE and self._is_code_empty(row):
            self.host._status("Enter item code first", 1500)
            column = COL_CODE
        index = table.get_model().index(row, column)
        if table.currentIndex() != index:
            # This commits the cell being left, then comes back here through
            # current_cell_changed for a cell that opens by itself.
            table.setCurrentIndex(index)
        if not table.isVisible() or not table.is_cell_editable(row, column):
            return False
        if (
            table.state() != QAbstractItemView.State.EditingState
            and table.currentIndex() == index
        ):
            table.edit(index)
        return bool(table.state() == QAbstractItemView.State.EditingState)

    def move_to_next_cell(self) -> None:
        if self.host.processing_cell:
            return
        table = self.host.item_table
        current = table.currentIndex()
        if not current.isValid():
            self.open_cell(0, COL_CODE)
            return
        row, column = current.row(), current.column()
        if column == COL_CODE:
            asked, self._just_asked = self._just_asked, False
            if self.take_lookup_failure() is not None:
                self.open_cell(row, COL_CODE)
                return
            unmatched = self._unmatched_code
            if unmatched == (row, self._code_text(row)) and not asked:
                try:
                    self._look_up_item(row)
                except StorageError as exc:
                    self._unmatched_code = unmatched
                    self.host._notify(str(exc), 5000, level="error")
                self._just_asked = False
            if self._unmatched_code == (row, self._code_text(row)):
                self.open_cell(row, COL_CODE)
                return
        if self._is_code_empty(row):
            self.host._status("Enter item code first", 1500)
            self.open_cell(row, COL_CODE)
            return
        next_row, next_column = self._next_edit_target(row, column)
        if next_row >= table.rowCount():
            self.add_empty_row()
        self.open_cell(next_row, next_column)

    def move_to_previous_cell(self) -> None:
        if self.host.processing_cell:
            return
        current = self.host.item_table.currentIndex()
        if not current.isValid():
            self.open_cell(0, COL_CODE)
            return
        self.open_cell(*self._previous_edit_target(current.row(), current.column()))

    def _next_edit_target(self, row: int, column: int) -> tuple[int, int]:
        for candidate in self._navigation_columns_for_row(row):
            if candidate > column:
                return row, candidate
        return row + 1, COL_CODE

    def _previous_edit_target(self, row: int, column: int) -> tuple[int, int]:
        for candidate in reversed(self._navigation_columns_for_row(row)):
            if candidate < column:
                return row, candidate
        if row > 0:
            return row - 1, self._navigation_columns_for_row(row - 1)[-1]
        return 0, COL_CODE

    def _navigation_columns_for_row(self, row: int) -> tuple[int, ...]:
        """Columns typed into, left to right; pieces only for per-piece items."""
        return tuple(
            column
            for column in navigation_columns()
            if column != COL_PIECES
            or self.host.item_table.is_cell_editable(row, COL_PIECES)
        )

    def _should_force_code_focus(self) -> bool:
        if not self._is_table_valid():
            return False
        focused = QApplication.focusWidget()
        table = self.host.item_table
        return focused is None or focused is table or table.isAncestorOf(focused)
