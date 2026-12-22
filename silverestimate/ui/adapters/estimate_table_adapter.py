from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtWidgets import QMessageBox
from shiboken6 import isValid

from silverestimate.domain.estimate_models import EstimateLineCategory

from ..estimate_entry_components import EstimateTableView
from ..estimate_entry_logic.constants import (
    COL_CODE,
    COL_ITEM_NAME,
    COL_PIECES,
    COL_PURITY,
    COL_WAGE_RATE,
)


class EstimateTableAdapter:
    """Encapsulate table manipulation for EstimateEntryWidget."""

    def __init__(self, owner, table: EstimateTableView) -> None:
        self._owner = owner
        self._table = table

    @staticmethod
    def _normalize_wage_type(value: object) -> str:
        return "PC" if str(value or "").strip().upper() == "PC" else "WT"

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

    def _table_runtime_available(self) -> bool:
        table = self._table
        if not self._qt_object_available(table):
            return False
        model = getattr(table, "_table_model", None)
        return model is not None and self._qt_object_available(model)

    def _owner_runtime_available(self) -> bool:
        return self._qt_object_available(self._owner)

    def _runtime_available(self) -> bool:
        return self._owner_runtime_available() and self._table_runtime_available()

    @staticmethod
    def _category_for_mode(owner) -> EstimateLineCategory:
        if getattr(owner, "return_mode", False):
            return EstimateLineCategory.RETURN
        if getattr(owner, "silver_bar_mode", False):
            return EstimateLineCategory.SILVER_BAR
        return EstimateLineCategory.REGULAR

    def _apply_mode_category(self, row: int) -> None:
        self._table.set_row_category(row, self._category_for_mode(self._owner))

    def populate_row(self, row_index: int, item_data: Mapping[str, object]) -> None:
        if row_index < 0 or row_index >= self._table.rowCount():
            return

        table = self._table
        owner = self._owner
        table.blockSignals(True)
        try:
            canonical_code = str(item_data.get("code", "") or "").strip()
            display_code = canonical_code.upper() if canonical_code else ""

            table.set_cell_text(row_index, COL_CODE, display_code)
            table.set_cell_text(
                row_index,
                COL_ITEM_NAME,
                str(item_data.get("name", "")),
            )
            table.set_cell_text(
                row_index,
                COL_PURITY,
                str(item_data.get("purity", 0.0)),
            )
            table.set_cell_text(
                row_index,
                COL_WAGE_RATE,
                str(item_data.get("wage_rate", 0.0)),
            )

            wage_type = self._normalize_wage_type(item_data.get("wage_type"))
            table.set_row_wage_type(row_index, wage_type)

            current_pieces = table.get_cell_edit_text(row_index, COL_PIECES).strip()
            if wage_type == "WT":
                table.set_cell_text(row_index, COL_PIECES, "0")
            elif not current_pieces or current_pieces == "0":
                table.set_cell_text(row_index, COL_PIECES, "1")

            # The row's category is established when the row is created or its
            # mode is selected. Item lookup must not reclassify an existing row.
            table.recalculate_row(row_index)
            owner.totals_controller.calculate_totals()
        except Exception as exc:  # pragma: no cover - UI failure reporting
            owner.logger.error(
                "Error populating row %s: %s", row_index + 1, exc, exc_info=True
            )
            QMessageBox.critical(
                owner,
                "Item Not Filled In",
                f"Row {row_index + 1} could not be filled in from the item."
                f"\n\nDetails: {exc}",
            )
            owner._status(f"Error populating row {row_index + 1}", 4000)
        finally:
            table.blockSignals(False)

    def add_empty_row(self) -> None:
        table = self._table
        owner = self._owner
        processing_cell_set = False

        try:
            if not self._runtime_available():
                return
            if table.rowCount() > 0:
                last_row = table.rowCount() - 1
                last_code = table.get_cell_text(last_row, COL_CODE).strip()
                if not last_code:
                    return

            owner.processing_cell = True
            processing_cell_set = True
            row = table.append_empty_row()
            if row < 0:
                return
            self._apply_mode_category(row)
        except RuntimeError:
            if not self._runtime_available():
                return
            raise
        except Exception as exc:  # pragma: no cover
            if not self._runtime_available():
                return
            owner.logger.error("Error adding empty row: %s", exc, exc_info=True)
            owner._notify("A new row could not be added.", 3500, level="error")
        finally:
            if processing_cell_set and self._owner_runtime_available():
                owner.processing_cell = False

    def refresh_empty_row_type(self) -> None:
        table = self._table
        owner = self._owner
        owner.logger.debug(
            "EstimateTableAdapter.refresh_empty_row_type rowCount=%s",
            table.rowCount(),
        )
        try:
            category = self._category_for_mode(owner)
            table.blockSignals(True)
            try:
                for row in range(table.rowCount()):
                    if table.get_cell_text(row, COL_CODE).strip():
                        continue
                    table.set_row_category(row, category)
            finally:
                table.blockSignals(False)
        except Exception as exc:  # pragma: no cover
            owner.logger.error(
                "Failed to refresh empty row type: %s", exc, exc_info=True
            )

    def focus_on_empty_row(self, *, update_visuals: bool = False) -> None:
        """Open the first blank row's code, adding a row when there is none."""
        table = self._table
        owner = self._owner
        if update_visuals:
            self.refresh_empty_row_type()
            owner.totals_controller.calculate_totals()
        rows = range(table.rowCount())
        blank = next(
            (row for row in rows if not table.get_cell_text(row, COL_CODE).strip()),
            None,
        )
        if blank is None:
            self.add_empty_row()
            blank = table.rowCount() - 1
        owner.table_controller.open_cell(blank, COL_CODE)
