"""Integration tests for EstimateEntryWidget real user workflows."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit

from silverestimate.domain.estimate_models import EstimateLineCategory
from silverestimate.ui.estimate_entry_logic import (
    COL_CODE,
    COL_GROSS,
    COL_PIECES,
    COL_POLY,
    COL_PURITY,
    COL_TYPE,
    COL_WAGE_RATE,
)

# ============================================================================
# Adapter Layer Tests - Add Row Functionality
# ============================================================================


def test_adapter_reuses_empty_row_and_preserves_filled_rows(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    widget.table_controller.clear_all_rows()
    adapter = widget.table_controller._get_table_adapter()
    table = widget.item_table

    adapter.add_empty_row()
    assert table.rowCount() == 1
    assert table.get_cell_text(0, COL_TYPE) == "Regular"

    adapter.add_empty_row()
    assert table.rowCount() == 1

    table.set_cell_text(0, COL_CODE, "CACHE1")
    adapter.add_empty_row()
    assert table.rowCount() == 2
    assert table.get_cell_text(0, COL_CODE) == "CACHE1"


# ============================================================================
# Adapter Layer Tests - Populate Row
# ============================================================================


def test_adapter_populate_row_pc_restores_one_after_wt_zero(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    widget.table_controller.clear_all_rows()
    widget.table_controller._get_table_adapter().add_empty_row()
    widget.table_controller._get_table_adapter().populate_row(
        0,
        {
            "code": "wt001",
            "name": "WT Item",
            "purity": 92.5,
            "wage_rate": 10.0,
            "wage_type": "WT",
        },
    )
    table = widget.item_table
    assert table.get_cell_text(0, COL_PIECES) == "0"
    index = table.model().index(0, COL_PIECES)
    assert not (table.model().flags(index) & Qt.ItemFlag.ItemIsEditable)

    widget.table_controller._get_table_adapter().populate_row(
        0,
        {
            "code": "pc001",
            "name": "PC Item",
            "purity": 92.5,
            "wage_rate": 10.0,
            "wage_type": "PC",
        },
    )
    table = widget.item_table
    assert table.get_cell_text(0, COL_PIECES) == "1"
    index = table.model().index(0, COL_PIECES)
    assert bool(table.model().flags(index) & Qt.ItemFlag.ItemIsEditable)


@pytest.mark.parametrize(
    "category",
    [EstimateLineCategory.RETURN, EstimateLineCategory.SILVER_BAR],
)
def test_adapter_populate_row_preserves_existing_row_type(
    make_estimate_widget, qt_app, fake_db, category
):
    widget = make_estimate_widget(fake_db)
    widget.table_controller.clear_all_rows()
    adapter = widget.table_controller._get_table_adapter()
    adapter.add_empty_row()
    table = widget.item_table
    table.set_row_category(0, category)

    adapter.populate_row(
        0,
        {
            "code": "updated",
            "name": "Updated Item Name",
            "purity": 92.5,
            "wage_rate": 10.0,
            "wage_type": "WT",
        },
    )

    assert table.get_cell_text(0, COL_TYPE) == category.display_name()
    assert table.get_row_state(0).category is category


# ============================================================================
# Model/View Architecture Tests
# ============================================================================


def test_cell_text_and_model_updates_round_trip(make_estimate_widget, qt_app, fake_db):
    """Edits through either API remain visible through the other."""
    widget = make_estimate_widget(fake_db)
    widget.table_controller.clear_all_rows()
    widget.table_controller._get_table_adapter().add_empty_row()

    table = widget.item_table
    table.set_cell_text(0, COL_CODE, "SYNC123")

    # Verify model was updated
    model = table.get_model()
    index = model.index(0, COL_CODE)
    model_data = model.data(index, Qt.ItemDataRole.DisplayRole)

    assert model_data == "SYNC123", "Model should be updated"
    # Update model directly
    model.setData(index, "DIRECT123", Qt.ItemDataRole.EditRole)

    assert table.get_cell_text(0, COL_CODE) == "DIRECT123"


# ============================================================================
# Table Row Helper Tests
# ============================================================================


# ============================================================================
# Focus and Navigation Tests
# ============================================================================


def test_adapter_focus_on_empty_row(make_estimate_widget, qt_app, fake_db):
    """Test adapter.focus_on_empty_row() finds or creates empty row."""
    widget = make_estimate_widget(fake_db)
    widget.table_controller.clear_all_rows()

    # No rows - should create one
    widget.table_controller._get_table_adapter().focus_on_empty_row()
    assert widget.item_table.rowCount() == 1

    # Add code to first row
    table = widget.item_table
    table.set_cell_text(0, COL_CODE, "FILLED")

    # Should create new empty row
    widget.table_controller._get_table_adapter().focus_on_empty_row()
    assert table.rowCount() == 2


# ============================================================================
# Async/Timer Tests (Critical for catching delayed operations)
# ============================================================================


def test_widget_initialization_with_timers(make_estimate_widget, qtbot, fake_db):
    """Test that widget initialization completes including timer-delayed operations.

    This test catches issues with QTimer.singleShot operations like
    force_focus_to_first_cell() which are missed by synchronous tests.
    """
    widget = make_estimate_widget(fake_db)
    widget.show()
    qtbot.waitUntil(lambda: widget.item_table.rowCount() > 0, timeout=1500)
    qtbot.waitUntil(
        lambda: widget.item_table.findChild(QLineEdit) is not None,
        timeout=1500,
    )
    current_index = widget.item_table.currentIndex()
    assert current_index.isValid()
    assert current_index.column() == COL_CODE

    editor = widget.item_table.findChild(QLineEdit)
    assert editor is not None
    qtbot.keyClicks(editor, "AB12")
    assert editor.text() == "AB12"


def test_navigation_target_mapping_is_consistent(make_estimate_widget, qt_app, fake_db):
    """Test cursor navigation mapping helpers for deterministic movement."""
    widget = make_estimate_widget(fake_db)
    widget.table_controller.clear_all_rows()
    widget.table_controller._get_table_adapter().add_empty_row()
    widget.item_table.set_cell_text(0, COL_CODE, "WT001")
    widget.table_controller._get_table_adapter().add_empty_row()
    widget.item_table.set_cell_text(1, COL_CODE, "PC001")
    model = widget.item_table.get_model()
    assert model.set_row_wage_type(0, "WT")
    assert model.set_row_wage_type(1, "PC")

    wt_row = 0
    pc_row = 1

    assert widget.table_controller._next_edit_target(wt_row, COL_WAGE_RATE) == (
        wt_row + 1,
        COL_CODE,
    )
    assert widget.table_controller._previous_edit_target(wt_row + 1, COL_CODE) == (
        wt_row,
        COL_WAGE_RATE,
    )

    row = pc_row
    assert widget.table_controller._next_edit_target(row, COL_CODE) == (
        row,
        COL_GROSS,
    )
    assert widget.table_controller._next_edit_target(row, COL_GROSS) == (
        row,
        COL_POLY,
    )
    assert widget.table_controller._next_edit_target(row, COL_POLY) == (
        row,
        COL_PURITY,
    )
    assert widget.table_controller._next_edit_target(row, COL_PURITY) == (
        row,
        COL_WAGE_RATE,
    )
    assert widget.table_controller._next_edit_target(row, COL_WAGE_RATE) == (
        row,
        COL_PIECES,
    )
    assert widget.table_controller._next_edit_target(row, COL_PIECES) == (
        row + 1,
        COL_CODE,
    )

    assert widget.table_controller._previous_edit_target(row, COL_PIECES) == (
        row,
        COL_WAGE_RATE,
    )
    assert widget.table_controller._previous_edit_target(row, COL_WAGE_RATE) == (
        row,
        COL_PURITY,
    )
    assert widget.table_controller._previous_edit_target(row, COL_PURITY) == (
        row,
        COL_POLY,
    )
    assert widget.table_controller._previous_edit_target(row, COL_POLY) == (
        row,
        COL_GROSS,
    )
    assert widget.table_controller._previous_edit_target(row, COL_GROSS) == (
        row,
        COL_CODE,
    )
    assert widget.table_controller._previous_edit_target(row, COL_CODE) == (
        row - 1,
        COL_WAGE_RATE,
    )
    assert widget.table_controller._previous_edit_target(0, COL_CODE) == (
        0,
        COL_CODE,
    )


def test_revisiting_row_with_same_code_preserves_manual_overrides(
    make_estimate_widget, qtbot, fake_db
):
    """Unchanged code commit must not reapply item-master defaults."""
    widget = make_estimate_widget(fake_db)
    widget.table_controller.clear_all_rows()
    widget.table_controller._get_table_adapter().add_empty_row()
    table = widget.item_table

    lookup_calls = []
    master_item = {
        "code": "ITM1",
        "name": "Item Master Name",
        "purity": 91.6,
        "wage_rate": 10.0,
        "wage_type": "WT",
    }

    def fill_from_code(row, code):
        lookup_calls.append((row, code))
        widget.table_controller._get_table_adapter().populate_row(row, master_item)
        return True

    widget.table_controller.fill_from_code = fill_from_code

    # Initial lookup/populate from item master.
    table.set_cell_text(0, COL_CODE, "ITM1")
    qtbot.waitUntil(lambda: len(lookup_calls) >= 1, timeout=1000)
    initial_lookup_count = len(lookup_calls)

    # User manually overrides row values.
    table.set_cell_text(0, COL_PURITY, "95.5")
    table.set_cell_text(0, COL_WAGE_RATE, "22.0")
    assert table.get_cell_text(0, COL_PURITY) == "95.50"
    assert table.get_cell_text(0, COL_WAGE_RATE) == "22.00"

    # Revisit/commit same code value. Should be treated as no-op.
    code_index = table.get_model().index(0, COL_CODE)
    assert table.get_model().setData(code_index, "ITM1", Qt.ItemDataRole.EditRole)
    qtbot.wait(40)

    assert len(lookup_calls) == initial_lookup_count
    assert table.get_cell_text(0, COL_PURITY) == "95.50"
    assert table.get_cell_text(0, COL_WAGE_RATE) == "22.00"
