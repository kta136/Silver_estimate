"""The entry grid driven the way it is used: real keys, real clicks, real lookups."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QLineEdit, QMessageBox

from silverestimate.domain.estimate_entry import EstimateEntryRowState
from silverestimate.domain.estimate_models import EstimateLineCategory
from silverestimate.persistence.errors import StorageError
from silverestimate.services.estimate_calculator import with_calculated_amounts
from silverestimate.ui.estimate_entry_logic.constants import (
    COL_CODE,
    COL_FINE_WT,
    COL_GROSS,
    COL_NET_WT,
    COL_PIECES,
    COL_POLY,
    COL_PURITY,
    COL_WAGE_AMT,
    COL_WAGE_RATE,
)
from tests.ui.test_history_safeguards import history_db

__all__ = ["history_db"]

Key = Qt.Key
CTRL = Qt.KeyboardModifier.ControlModifier
RETURN_MODE = (Key.Key_R, "return_mode")
BAR_MODE = (Key.Key_B, "silver_bar_mode")


class Grid:
    """What a user can do and see in the entry table."""

    def __init__(self, widget, qtbot):
        self.widget = widget
        self.qtbot = qtbot
        self.table = widget.item_table

    @property
    def editor(self) -> QLineEdit | None:
        if self.table.state() != QAbstractItemView.State.EditingState:
            return None
        return self.table.indexWidget(self.table.currentIndex())

    @property
    def at(self) -> tuple[int, int]:
        index = self.table.currentIndex()
        return index.row(), index.column()

    @property
    def rows(self) -> list[EstimateEntryRowState]:
        return [row for row in self.table.get_all_rows() if row.code]

    def type(self, text: str) -> None:
        """Type without waiting: every character goes where the focus is now."""
        for character in text:
            QTest.keyClicks(self.editor, character)

    def press(self, key, modifier=Qt.KeyboardModifier.NoModifier) -> None:
        QTest.keyClick(self.editor or self.table, key, modifier)

    def click(self, row: int, column: int) -> None:
        index = self.table.get_model().index(row, column)
        assert self.table.viewport().rect().contains(self.table.visualRect(index))
        QTest.mouseClick(
            self.table.viewport(),
            Qt.MouseButton.LeftButton,
            pos=self.table.visualRect(index).center(),
        )

    def fill(self, rows, *, blank_row=True) -> None:
        self.table.replace_all_rows(list(rows))
        if blank_row:
            self.widget.table_controller.add_empty_row()
        self.widget._set_unsaved(False, force=True)


@pytest.fixture
def grid(history_db, make_estimate_widget, qtbot, monkeypatch):
    history_db.add_item("PCS", "Per piece", 80, "PC", 5)
    widget = make_estimate_widget(history_db)
    del widget.table_controller.fill_from_code
    monkeypatch.setattr(
        "silverestimate.ui.estimate_entry_table_controller.ItemSelectionDialog.exec",
        lambda self: 0,
    )
    widget.resize(1366, 728)
    widget.show()
    widget.activateWindow()
    qtbot.waitUntil(lambda: Grid(widget, qtbot).editor is not None, timeout=2000)
    return Grid(widget, qtbot)


def _row(code="REG", **values):
    row = EstimateEntryRowState(
        code=code, name=code, gross=50, purity=80, wage_rate=10, pieces=0
    )
    return with_calculated_amounts(replace(row, **values))


# Entering a line -----------------------------------------------------------


@pytest.mark.parametrize("key", [Key.Key_Return, Key.Key_Enter, Key.Key_Tab])
def test_a_line_can_be_typed_without_waiting_for_the_screen(grid, key):
    for text in ("reg", "50", "2.5", "125.5", "12"):
        grid.type(text)
        grid.press(key)

    [row] = grid.rows
    assert (row.gross, row.poly, row.purity, row.wage_rate) == (50, 2.5, 125.5, 12)
    assert (row.net_weight, row.fine_weight, row.wage_amount) == (47.5, 59.61, 570)
    assert grid.at == (1, COL_CODE)
    assert grid.editor is not None and grid.editor.text() == ""


def test_pieces_are_a_stop_only_for_per_piece_items(grid):
    grid.type("PCS")
    for expected in (COL_GROSS, COL_POLY, COL_PURITY, COL_WAGE_RATE, COL_PIECES):
        grid.press(Key.Key_Return)
        assert grid.at == (0, expected)
    # Grouping used to turn this into zero; the comma is now simply not taken.
    grid.type("1,000")
    grid.press(Key.Key_Return)
    assert grid.at == (1, COL_CODE)
    assert grid.rows[0].pieces == 1000
    assert grid.rows[0].wage_amount == 5000


@pytest.mark.parametrize("before", [_row("RET"), None], ids=["another", "new-line"])
def test_a_code_that_cannot_be_looked_up_leaves_the_line_as_it_was(
    grid, history_db, monkeypatch, before
):
    def fail(_code):
        raise StorageError("Could not look up the item")

    toasts = []
    grid.widget.main_window.show_toast = lambda text, **_: toasts.append(text)
    grid.fill([before] if before else [])
    grid.click(0, COL_CODE)
    as_it_was = grid.table.get_all_rows()

    with monkeypatch.context() as broken:
        broken.setattr(history_db, "get_item_by_code", fail)
        grid.type("REG")
        grid.press(Key.Key_Return)

    assert toasts == ["Could not look up the item"]
    assert grid.table.get_all_rows() == as_it_was
    assert not grid.widget.has_unsaved_changes()
    assert grid.at == (0, COL_CODE) and grid.editor is not None

    grid.editor.selectAll()
    grid.type("REG")
    grid.press(Key.Key_Return)
    assert (grid.rows[0].code, grid.rows[0].purity) == ("REG", 90)
    assert grid.at == (0, COL_GROSS)


def test_nothing_is_saved_when_the_last_code_cannot_be_looked_up(
    grid, history_db, monkeypatch
):
    def fail(_code):
        raise StorageError("Could not look up the item")

    toasts = []
    grid.widget.main_window.show_toast = lambda text, **_: toasts.append(text)
    grid.fill([_row("RET")])
    grid.widget.voucher_edit.setText("5")
    grid.click(0, COL_CODE)

    with monkeypatch.context() as broken:
        broken.setattr(history_db, "get_item_by_code", fail)
        grid.type("REG")
        grid.widget.save_estimate()

    assert set(toasts) == {"Could not look up the item"}
    assert not history_db.estimate_exists("5")

    # The next code is an ordinary one again.
    grid.click(0, COL_CODE)
    grid.editor.selectAll()
    grid.type("REG")
    grid.press(Key.Key_Return)
    assert (grid.rows[0].code, grid.at) == ("REG", (0, COL_GROSS))


@pytest.mark.parametrize("key", [Key.Key_Backspace, Key.Key_Backtab])
def test_going_back_visits_the_same_cells(grid, key):
    grid.fill([_row(), _row("PCS", wage_type="PC", pieces=3)])
    grid.click(1, COL_CODE)
    assert grid.at == (1, COL_CODE)
    grid.press(Key.Key_Backtab)
    seen = [grid.at]
    for _ in range(4):
        if key == Key.Key_Backspace:
            grid.editor.clear()
        grid.press(key)
        seen.append(grid.at)
    assert seen == [
        (0, column)
        for column in (COL_WAGE_RATE, COL_PURITY, COL_POLY, COL_GROSS, COL_CODE)
    ]


@pytest.mark.parametrize("column", [COL_NET_WT, COL_FINE_WT])
def test_enter_on_a_calculated_cell_goes_to_the_next_typed_cell(grid, column):
    grid.fill([_row()])
    grid.click(0, column)
    grid.press(Key.Key_Return)
    assert grid.at in {(0, COL_PURITY), (1, COL_CODE)}
    assert grid.editor is not None


def test_a_code_is_required_before_anything_else(grid):
    grid.press(Key.Key_Return)
    assert grid.at == (0, COL_CODE)
    grid.click(0, COL_GROSS)
    assert grid.at == (0, COL_CODE)
    assert grid.editor is not None


def test_an_unknown_code_keeps_the_cursor_until_an_item_is_chosen(grid, monkeypatch):
    grid.type("NOPE")
    asked = []
    choice = None

    def prompt(code):
        asked.append(code)
        return choice

    monkeypatch.setattr(grid.widget.table_controller, "_choose_item", prompt)
    grid.press(Key.Key_Return)
    assert (asked, grid.at) == (["NOPE"], (0, COL_CODE))
    choice = {"code": "REG", "name": "REG", "purity": 90, "wage_rate": 10}
    grid.press(Key.Key_Return)
    assert (asked, grid.at) == (["NOPE", "NOPE"], (0, COL_GROSS))
    assert grid.rows[0].code == "REG"


# Lines already there ---------------------------------------------------------


def test_walking_through_an_old_line_changes_nothing(grid):
    # Recorded under older rounding: recalculating would give other amounts.
    old = replace(
        _row(line_key="old", snapshot_version=1),
        gross=10.127,
        net_weight=10.127,
        fine_weight=8.102,
        wage_amount=101,
    )
    grid.fill([old])
    grid.click(0, COL_CODE)
    for _ in range(5):
        grid.press(Key.Key_Return)
    assert grid.at == (1, COL_CODE)
    row = grid.table.get_all_rows()[0]
    assert replace(row, row_index=old.row_index) == old
    assert not grid.widget.has_unsaved_changes()

    # Changing one value brings all of its amounts up to date.
    grid.click(0, COL_POLY)
    grid.type("1")
    grid.press(Key.Key_Return)
    row = grid.rows[0]
    assert (row.net_weight, row.fine_weight, row.wage_amount) == (9.13, 7.3, 91.3)


def _leave_by_mouse(grid):
    grid.click(1, COL_CODE)


def _leave_by_arrow(grid):
    grid.press(Key.Key_Down)


def _leave_by_page_key(grid):
    grid.press(Key.Key_PageDown)


def _leave_for_a_header_field(grid):
    grid.widget.note_edit.setFocus(Qt.FocusReason.MouseFocusReason)


@pytest.fixture(
    params=[
        _leave_by_mouse,
        _leave_by_arrow,
        _leave_by_page_key,
        _leave_for_a_header_field,
    ]
)
def leave(request, grid):
    """Every way out of a cell that is not Enter, Tab or Backspace."""

    def go():
        request.param(grid)
        grid.qtbot.wait(20)

    return go


def test_passing_the_code_of_a_line_that_lost_its_item_changes_nothing(grid):
    old = replace(_row(line_key="old", snapshot_version=1, tunch="80"), code="")
    grid.fill([old])
    grid.click(0, COL_CODE)
    grid.press(Key.Key_Tab)
    row = grid.table.get_all_rows()[0]
    assert replace(row, row_index=old.row_index) == old
    assert not grid.widget.has_unsaved_changes()


@pytest.mark.parametrize("column", [COL_GROSS, COL_PURITY, COL_WAGE_RATE])
def test_leaving_an_old_value_unchanged_never_rounds_it(grid, leave, column):
    old = replace(
        _row(line_key="old", snapshot_version=1),
        gross=10.127,
        net_weight=10.127,
        purity=80.005,
        wage_rate=9.995,
        fine_weight=8.102,
        wage_amount=101,
    )
    grid.fill([old])
    grid.click(0, column)
    leave()
    row = grid.table.get_all_rows()[0]
    assert replace(row, row_index=old.row_index) == old
    assert not grid.widget.has_unsaved_changes()


def test_a_cleared_weight_becomes_zero_however_the_cell_is_left(grid, leave):
    grid.fill([_row(poly=5, net_weight=45)])
    grid.click(0, COL_POLY)
    grid.press(Key.Key_Backspace)
    assert grid.editor.text() == ""
    leave()
    row = grid.rows[0]
    assert (row.poly, row.net_weight, row.fine_weight, row.wage_amount) == (
        0,
        50,
        40,
        500,
    )


def test_a_comma_cannot_change_what_a_weight_means(grid, leave):
    grid.fill([_row()])
    grid.click(0, COL_GROSS)
    grid.type("1,25")
    assert grid.editor.text() == "125"
    leave()
    assert (grid.rows[0].gross, grid.rows[0].fine_weight) == (125, 100)


def test_clicking_away_keeps_the_value_and_the_clicked_cell(grid):
    grid.fill([_row(), _row()])
    grid.click(1, COL_GROSS)
    grid.type("70")
    grid.click(0, COL_PURITY)
    grid.qtbot.wait(80)
    assert grid.at == (0, COL_PURITY)
    assert (grid.rows[1].net_weight, grid.rows[1].fine_weight) == (70, 56)
    grid.type("60")
    grid.press(Key.Key_Return)
    assert (grid.rows[0].purity, grid.rows[0].fine_weight) == (60, 30)


def test_calculated_amounts_get_the_room_they_need(grid):
    for text in ("reg", "999999.99", "0", "125.5", "12"):
        grid.type(text)
        grid.press(Key.Key_Return)

    assert grid.table.get_cell_display_text(0, COL_FINE_WT) == "12,54,999.99"
    for column in (COL_GROSS, COL_NET_WT, COL_FINE_WT, COL_WAGE_AMT):
        assert grid.table.columnWidth(column) >= grid.table.sizeHintForColumn(column)


def test_a_header_field_keeps_the_focus_after_leaving_the_grid(grid):
    grid.fill([_row()])
    grid.click(0, COL_GROSS)
    grid.type("70")
    rate = grid.widget.silver_rate_spin
    rate.setFocus(Qt.FocusReason.MouseFocusReason)
    grid.qtbot.wait(80)
    assert rate.hasFocus()
    assert grid.editor is None
    assert (grid.rows[0].gross, grid.rows[0].net_weight, grid.rows[0].poly) == (
        70,
        70,
        0,
    )


# Return and silver-bar entry -------------------------------------------------


@pytest.mark.parametrize("blank_row", [False, True])
@pytest.mark.parametrize("key, mode", [RETURN_MODE, BAR_MODE])
@pytest.mark.parametrize(
    "column, text, amounts",
    [
        (COL_GROSS, "70", (70, 56, 700)),
        (COL_POLY, "5", (45, 36, 450)),
        (COL_PURITY, "125.5", (50, 62.75, 500)),
        (COL_WAGE_RATE, "25", (50, 40, 1250)),
    ],
)
def test_changing_mode_finishes_the_open_cell_with_its_amounts(
    grid, history_db, blank_row, key, mode, column, text, amounts
):
    grid.fill([_row()], blank_row=blank_row)
    grid.click(0, column)
    grid.type(text)
    grid.press(key, CTRL)

    row = grid.rows[0]
    assert (row.net_weight, row.fine_weight, row.wage_amount) == amounts
    assert row.category is EstimateLineCategory.REGULAR
    assert getattr(grid.widget, mode)
    assert grid.widget.has_unsaved_changes()
    assert grid.at == (1, COL_CODE)
    assert grid.editor is not None

    grid.widget.voucher_edit.setText("700")
    assert grid.widget.workflow_controller.save_estimate(continue_editing=True)
    [line] = history_db.get_estimate_by_voucher("700")["items"]
    assert (line["net_wt"], line["fine"], line["wage"]) == amounts


def test_an_unfinished_value_keeps_the_mode_and_its_buttons(grid):
    grid.fill([_row()])
    grid.click(0, COL_GROSS)
    grid.type(".")
    grid.press(Key.Key_R, CTRL)
    assert not grid.widget.return_mode
    assert not grid.widget.return_toggle_button.isChecked()
    assert grid.at == (0, COL_GROSS)
    assert grid.rows[0].gross == 50


# Deleting and leaving --------------------------------------------------------


def test_deleting_twice_removes_the_two_rows_shown(grid):
    grid.fill([_row("REG"), _row("RET"), _row("BAR")])
    grid.click(1, COL_GROSS)
    grid.type("70")
    grid.press(Key.Key_D, CTRL)
    assert grid.at == (1, COL_CODE)
    grid.press(Key.Key_D, CTRL)
    assert [row.code for row in grid.rows] == ["REG"]

    grid.widget.workflow_controller.undo_row_deletion()
    grid.widget.workflow_controller.undo_row_deletion()
    assert [(row.code, row.net_weight) for row in grid.rows] == [
        ("REG", 50),
        ("RET", 70),
        ("BAR", 50),
    ]


def test_escape_only_drops_what_is_being_typed(grid, confirmations):
    grid.fill([_row()])
    grid.widget._mark_unsaved()
    grid.click(0, COL_GROSS)
    grid.type("70")
    grid.press(Key.Key_Escape)
    grid.press(Key.Key_Escape)
    assert grid.rows[0].gross == 50
    assert confirmations.shown == []
    assert grid.widget.isVisible()
    assert grid.widget.has_unsaved_changes()


def test_preview_refuses_an_invalid_row_like_save_does(grid, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: shown.append(a[1:]))
    grid.fill([_row(), _row("RET", poly=60)])
    grid.widget.workflow_controller.print_estimate()
    assert shown[0][0] == "Check the Estimate Rows"
    assert "Row 2: Poly weight cannot exceed gross weight." in shown[0][1]
    assert grid.at[0] == 1
