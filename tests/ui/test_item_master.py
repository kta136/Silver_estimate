import types

import pytest
from PySide6.QtCore import QItemSelectionModel, Qt

from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.persistence.errors import StorageError
from silverestimate.ui.application_theme import apply_light_application_theme
from silverestimate.ui.item_master import ItemMasterWidget
from tests.smoke.test_full_startup_smoke import _configure_smoke_font

ITEMS = [
    ("ITM001", "Ring", 92.5, "WT", 10.0),
    ("ITM002", "Anklet", 80.0, "PC", 5.0, "87 + loss"),
]


@pytest.fixture
def item_screen(qtbot, tmp_path):
    """Open item screens on a real database, and stop them before it closes."""
    db = DatabaseManager(str(tmp_path / "items.db"), "pass", device_secret=b"I" * 32)
    opened = []

    def open_screen(items=ITEMS, main_window=None):
        for item in items:
            db.add_item(*item)
        widget = ItemMasterWidget(db, main_window)
        qtbot.addWidget(widget)
        opened.append(widget)
        _wait_for_items(qtbot, widget)
        return widget

    yield open_screen
    for widget in opened:
        widget.shutdown_workers()
    db.close()


def _plain_items(*codes):
    return [(code, f"Item {code}", 90, "WT", 0) for code in codes]


def _wait_for_items(qtbot, widget):
    qtbot.waitUntil(lambda: widget._item_count_label.text() != "Loading…")


def _codes(widget):
    model = widget.items_model
    return [model.row_payload(row)["code"] for row in range(model.rowCount())]


def _search(qtbot, widget, text):
    widget.search_edit.setText(text)
    widget.search_items()
    _wait_for_items(qtbot, widget)


def test_item_master_selection_populates_form_and_clear_resets(item_screen):
    widget = item_screen()
    try:
        assert widget.items_model.rowCount() == 2
        assert widget._form_panel.minimumWidth() == 280
        assert widget._form_panel.maximumWidth() == 340
        assert widget._item_count_label.minimumWidth() >= 96
        assert "QComboBox QAbstractItemView" in widget.styleSheet()

        target_row = next(
            row
            for row in range(widget.items_model.rowCount())
            if widget.items_model.row_payload(row)["code"] == "ITM002"
        )
        index = widget.items_model.index(target_row, 0)
        widget.items_table.setCurrentIndex(index)
        widget.items_table.selectionModel().select(
            index,
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows,
        )
        widget.on_item_selected()

        assert widget.name_edit.text() == "Anklet"
        assert widget.tunch_edit.text() == "87 + loss"
        assert widget.tunch_edit.validator() is None
        # Two decimals, like the table and the estimate screen.
        assert widget.purity_edit.text() == "80.00"
        assert widget.wage_type_combo.currentData() == "PC"
        assert widget.wage_rate_edit.text() == "5.00"
        assert widget.update_button.isHidden() is False
        assert widget.add_button.isHidden() is True
        assert widget.delete_button.isHidden() is False

        widget.clear_form()

        assert widget.code_edit.text() == ""
        assert widget.tunch_edit.text() == ""
        assert widget.update_button.isHidden() is True
        assert widget.delete_button.isEnabled() is False
        # Nothing to delete while a new item is being typed.
        assert widget.delete_button.isHidden() is True
        assert widget.add_button.isHidden() is False
        # Most items are charged per gram, so that is the default.
        assert widget.wage_type_combo.currentData() == "WT"
        assert widget.items_table.selectionModel().hasSelection() is False
    finally:
        widget.deleteLater()


def test_item_master_accepts_numeric_and_text_tunch_above_100(qtbot, item_screen):
    widget = item_screen()
    widget.code_edit.setText("HIGH")
    widget.name_edit.setText("High Tunch")
    widget.tunch_edit.setText("125.50% + loss")
    qtbot.keyClicks(widget.purity_edit, "125.50")
    assert widget.purity_edit.text() == "125.50"
    assert widget.purity_edit.hasAcceptableInput()

    widget.add_item()

    saved = widget.db_manager.get_item_by_code("HIGH")
    assert saved["purity"] == 125.5
    assert saved["tunch"] == "125.50% + loss"


def test_item_master_explains_a_mistake_beside_the_form(item_screen, monkeypatch):
    widget = item_screen()
    widget.show()
    boxes = []
    monkeypatch.setattr(
        "silverestimate.ui.item_master.QMessageBox.warning",
        lambda *args: boxes.append(args),
    )
    try:
        widget.code_edit.setText("NEW01")
        widget.add_item()

        # No message box: the form says what is missing and focuses the field.
        assert boxes == []
        assert widget.form_error_label.isVisible()
        assert widget.form_error_label.text() == "Item name is required."
        assert widget.focusWidget() is widget.name_edit

        widget.name_edit.setText("Ring")
        widget.name_edit.textEdited.emit("Ring")
        assert not widget.form_error_label.isVisible()

        widget.code_edit.setText("ITM002")
        widget.add_item()
        assert "already in use" in widget.form_error_label.text()
        assert "Update" not in widget.form_error_label.text()
        assert widget.focusWidget() is widget.code_edit
    finally:
        # Leave nothing unsaved, so closing the widget asks no question.
        widget._clean_form = widget._form_values()
        widget.deleteLater()


def test_item_master_count_reads_naturally(qtbot, item_screen):
    widget = item_screen()
    assert widget._item_count_label.text() == "2 items"
    _search(qtbot, widget, "ank")
    assert _codes(widget) == ["ITM002"]
    assert widget._item_count_label.text() == "1 match"
    _search(qtbot, widget, "itm")
    assert widget._item_count_label.text() == "2 matches"
    _search(qtbot, widget, "zzzz")
    assert widget._item_count_label.text() == "No matches"


def test_item_master_delete_names_the_action(item_screen, confirmations):
    widget = item_screen()
    try:
        widget.items_table.selectRow(0)
        code = widget.code_edit.text()
        confirmations.answer("Cancel")
        widget.delete_item()
        assert confirmations.shown == [f"Delete Item: <b>Delete item {code}?</b>"]
        assert widget.code_edit.text() == code
    finally:
        widget.deleteLater()


def test_item_master_lists_codes_from_a_to_z(item_screen):
    widget = item_screen(reversed(ITEMS))

    header = widget.items_table.horizontalHeader()
    assert header.sortIndicatorSection() == 0
    assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
    assert _codes(widget) == ["ITM001", "ITM002"]


def test_a_long_catalog_is_listed_and_sorted_in_full(qtbot, item_screen):
    widget = item_screen([("LAST", "Fine Item", 125.5, "WT", 0)])
    widget.db_manager.upsert_item_catalog(
        [
            {
                "code": f"I{number:04}",
                "name": "Item",
                "purity": 90,
                "wage_type": "WT",
                "wage_rate": 0,
            }
            for number in range(1200)
        ]
    )
    widget.load_items()
    _wait_for_items(qtbot, widget)

    assert widget._item_count_label.text() == "1201 items"
    assert _codes(widget)[-1] == "LAST"

    # The highest purity comes last by code, and is still found by sorting.
    widget.items_table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
    assert _codes(widget)[0] == "LAST"


def test_item_master_marks_the_field_and_keeps_its_buttons_in_place(item_screen):
    widget = item_screen()
    widget.show()
    try:
        layout = widget._form_panel.layout()
        # What to fix is said above the buttons, so they never move.
        buttons = widget._form_buttons
        assert layout.indexOf(widget.form_error_label) < layout.indexOf(buttons)
        assert layout.indexOf(widget.dirty_label) < layout.indexOf(buttons)
        # Nothing typed yet: no empty line holds the buttons apart.
        assert not widget.dirty_label.isVisible()

        widget.code_edit.setText("NEW01")
        widget.add_item()
        assert widget.name_edit.property("invalid") == "true"
        assert widget.code_edit.property("invalid") == "false"

        widget.name_edit.setText("Ring")
        widget.name_edit.textEdited.emit("Ring")
        assert widget.name_edit.property("invalid") == "false"
        assert widget.dirty_label.isVisible()
    finally:
        widget._clean_form = widget._form_values()
        widget.deleteLater()


def test_item_master_unsaved_prompt_keeps_edits_on_cancel_and_restores_on_discard(
    item_screen, confirmations
):
    widget = item_screen()
    widget.items_table.selectRow(0)
    original = widget.name_edit.text()
    original_code = widget.code_edit.text()
    widget.name_edit.setText("Changed")

    confirmations.always("Cancel")
    widget.items_table.selectRow(1)
    assert widget.code_edit.text() == original_code
    assert widget.name_edit.text() == "Changed"
    assert not widget.confirm_discard_edits()
    assert widget.name_edit.text() == "Changed"

    confirmations.always("Discard")
    assert widget.confirm_discard_edits()
    assert widget.name_edit.text() == original
    assert not widget.dirty_label.text()
    assert confirmations.shown[-1].startswith("Unsaved Item Changes")


def test_a_long_item_name_shows_its_start_in_the_form(item_screen):
    long_name = "Very Long Descriptive Jewellery Item Name Number 7 With Extra Words"
    widget = item_screen([("ITM001", long_name, 92.5, "WT", 10.0)])
    widget.resize(1280, 640)
    widget.show()
    try:
        index = widget.items_model.index(0, 0)
        widget.items_table.setCurrentIndex(index)
        widget.items_table.selectionModel().select(
            index,
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows,
        )
        widget.on_item_selected()

        assert widget.name_edit.text() == long_name
        # setText leaves the cursor at the end, so only the tail would show.
        assert widget.name_edit.cursorPosition() == 0
    finally:
        widget.deleteLater()


def test_the_form_fits_a_1280x720_screen_without_scrolling(
    qtbot, qt_application_state, item_screen
):
    _configure_smoke_font(qt_application_state)
    apply_light_application_theme(qt_application_state)
    widget = item_screen()
    # Offscreen the menu bar is inside the window; on Windows it is in the
    # title bar, so this is a little stricter than the real thing.
    widget.resize(1280, 629)
    widget.show()
    qtbot.waitUntil(widget.isVisible)
    index = widget.items_model.index(0, 0)
    widget.items_table.setCurrentIndex(index)
    widget.items_table.selectionModel().select(
        index,
        QItemSelectionModel.SelectionFlag.ClearAndSelect
        | QItemSelectionModel.SelectionFlag.Rows,
    )
    widget.on_item_selected()
    qtbot.wait(60)

    form_scroll = widget._form_panel.parentWidget().parentWidget()
    assert not form_scroll.verticalScrollBar().isVisible()
    assert widget.update_button.isVisible()
    assert widget.delete_button.isVisible()
    bottom = widget.delete_button.mapTo(
        widget, widget.delete_button.rect().bottomLeft()
    )
    assert bottom.y() < widget.height()
    # Save and Cancel are one row, so the primary action stays beside Cancel.
    assert widget.update_button.geometry().y() == widget.clear_button.geometry().y()
    assert (
        widget.update_button.geometry().right() < widget.clear_button.geometry().left()
    )


def test_search_lists_items_starting_with_the_term_first(qtbot, item_screen):
    widget = item_screen(_plain_items("AXB", "BA1", "BZ1", "CC1"))
    header = widget.items_table.horizontalHeader()
    assert _codes(widget) == ["AXB", "BA1", "BZ1", "CC1"]

    _search(qtbot, widget, "b")
    assert _codes(widget) == ["BA1", "BZ1", "AXB"]

    # Clearing the search goes back to the catalog in code order.
    _search(qtbot, widget, "")
    assert _codes(widget) == ["AXB", "BA1", "BZ1", "CC1"]
    assert header.sortIndicatorSection() == 0

    # A column the user chose to sort by stays, with and without a search.
    widget.items_table.sortByColumn(0, Qt.SortOrder.DescendingOrder)
    _search(qtbot, widget, "b")
    assert _codes(widget) == ["BZ1", "BA1", "AXB"]
    _search(qtbot, widget, "")
    assert _codes(widget) == ["CC1", "BZ1", "BA1", "AXB"]


def test_saving_and_deleting_keep_the_search(qtbot, item_screen, confirmations):
    widget = item_screen(_plain_items("KEEP1", "OTHER1"))
    db = widget.db_manager
    _search(qtbot, widget, "KEEP")

    widget.code_edit.setText("KEEP2")
    widget.name_edit.setText("Second")
    widget.purity_edit.setText("90")
    widget.add_item()
    _wait_for_items(qtbot, widget)
    assert widget.search_edit.text() == "KEEP"
    assert _codes(widget) == ["KEEP1", "KEEP2"]

    widget.items_table.selectRow(0)
    widget.on_item_selected()
    confirmations.always("Delete Item")
    widget.delete_item()
    _wait_for_items(qtbot, widget)
    assert _codes(widget) == ["KEEP2"]

    # An import reloads the list the same way.
    for item in _plain_items("KEEP3", "OTHER2"):
        db.add_item(*item)
    widget.load_items()
    _wait_for_items(qtbot, widget)
    assert _codes(widget) == ["KEEP2", "KEEP3"]


def test_escape_clears_a_new_item_and_one_whose_row_is_filtered_out(
    qtbot, item_screen, confirmations
):
    widget = item_screen(_plain_items("AA1", "BB1"))
    widget.name_edit.setText("Half typed")

    # Typed work is asked about, as when leaving an item being edited.
    confirmations.answer("Cancel", "Discard")
    qtbot.keyClick(widget, Qt.Key.Key_Escape)
    assert widget.name_edit.text() == "Half typed"
    qtbot.keyClick(widget, Qt.Key.Key_Escape)
    assert widget.name_edit.text() == ""
    assert len(confirmations.shown) == 2

    widget.items_table.selectRow(0)
    widget.on_item_selected()
    assert widget.code_edit.text() == "AA1"
    _search(qtbot, widget, "BB")
    qtbot.keyClick(widget, Qt.Key.Key_Escape)
    assert widget.code_edit.text() == ""
    assert not widget.code_edit.isReadOnly()


def test_stopping_the_workers_ends_the_search_thread_for_good(qtbot, tmp_path):
    db = DatabaseManager(str(tmp_path / "items.db"), "pass", device_secret=b"I" * 32)
    widget = ItemMasterWidget(db)
    qtbot.addWidget(widget)
    try:
        db.add_item("AA1", "Item", 90, "WT", 0)
        widget.search_edit.setText("AA")

        widget.shutdown_workers()
        widget.shutdown_workers()

        assert not widget._search_timer.isActive()
        qtbot.waitUntil(lambda: not widget._load_runner._thread.is_alive())
        # A reload asked for while the program closes is ignored, not an error.
        widget.load_items()
    finally:
        db.close()


@pytest.mark.parametrize(
    "failing, title",
    [
        ("get_item_by_code", "Item Not Added"),
        ("add_item", "Item Not Added"),
        ("update_item", "Item Not Saved"),
        ("delete_item", "Item Not Deleted"),
    ],
)
def test_a_failed_change_says_why_and_keeps_the_form(
    item_screen, monkeypatch, confirmations, failing, title
):
    notes = []
    widget = item_screen(
        main_window=types.SimpleNamespace(
            show_status_message=lambda *_args: None,
            show_toast=lambda *args, **_: notes.append(args),
        )
    )
    shown = []
    monkeypatch.setattr(
        "silverestimate.ui.item_master.QMessageBox.critical",
        lambda *args: shown.append(args[1:]),
    )

    def fail(*_args, **_kwargs):
        raise StorageError("disk is full")

    monkeypatch.setattr(widget.db_manager, failing, fail)
    if title == "Item Not Added":
        widget.code_edit.setText("NEW01")
        widget.name_edit.setText("New Item")
        change = widget.add_item
    else:
        widget.items_table.selectRow(0)
        widget.name_edit.setText("Changed Name")
        change = widget.update_item
        if title == "Item Not Deleted":
            confirmations.always("Delete Item")
            change = widget.delete_item
    typed = widget._form_values()

    change()

    assert [title] == [box[0] for box in shown]
    assert "disk is full" in shown[0][1]
    assert widget._form_values() == typed
    assert notes == []
    widget._clean_form = widget._form_values()
