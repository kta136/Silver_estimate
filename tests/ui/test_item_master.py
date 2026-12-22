import sqlite3
import types

import pytest
from PySide6.QtCore import QItemSelectionModel, Qt

from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.persistence.items_repository import fetch_item_catalog_page
from silverestimate.ui.application_theme import apply_light_application_theme
from silverestimate.ui.item_master import ItemMasterWidget
from tests.smoke.test_full_startup_smoke import _configure_smoke_font


class _StubDbManager:
    def __init__(self):
        self._rows = [
            {
                "code": "ITM001",
                "name": "Ring",
                "tunch": None,
                "purity": 92.5,
                "wage_type": "WT",
                "wage_rate": 10.0,
            },
            {
                "code": "ITM002",
                "name": "Anklet",
                "tunch": "87 + loss",
                "purity": 80.0,
                "wage_type": "PC",
                "wage_rate": 5.0,
            },
        ]
        self.search_calls = []

    def get_all_items(self):
        return list(self._rows)

    def search_items(self, term):
        self.search_calls.append(term)
        normalized = (term or "").strip().lower()
        return [
            row
            for row in self._rows
            if normalized in row["code"].lower() or normalized in row["name"].lower()
        ]

    def get_item_by_code(self, code):
        for row in self._rows:
            if row["code"] == code:
                return dict(row)
        return None

    def add_item(self, *args, **kwargs):
        del args, kwargs
        return True

    def update_item(self, *args, **kwargs):
        del args, kwargs
        return True

    def delete_item(self, *args, **kwargs):
        del args, kwargs
        return True


def test_item_master_selection_populates_form_and_clear_resets(qtbot):
    db = _StubDbManager()
    main_window = types.SimpleNamespace(show_status_message=lambda *_args: None)
    widget = ItemMasterWidget(db, main_window)
    qtbot.addWidget(widget)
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


def test_item_master_search_reloads_table_model(qtbot):
    db = _StubDbManager()
    widget = ItemMasterWidget(db)
    qtbot.addWidget(widget)
    try:
        widget.search_edit.setText("ank")
        widget.search_items()

        assert db.search_calls == ["ank"]
        assert widget.items_model.rowCount() == 1
        assert widget.items_model.row_payload(0)["code"] == "ITM002"
    finally:
        widget.deleteLater()


def test_item_master_accepts_numeric_and_text_tunch_above_100(qtbot, monkeypatch):
    db = _StubDbManager()
    widget = ItemMasterWidget(db)
    qtbot.addWidget(widget)
    saved = []
    monkeypatch.setattr(
        db, "add_item", lambda *args, **kwargs: saved.append((args, kwargs)) or True
    )
    widget.code_edit.setText("HIGH")
    widget.name_edit.setText("High Tunch")
    widget.tunch_edit.setText("125.50% + loss")
    qtbot.keyClicks(widget.purity_edit, "125.50")
    assert widget.purity_edit.text() == "125.50"
    assert widget.purity_edit.hasAcceptableInput()

    widget.add_item()

    assert len(saved) == 1
    assert saved[0][0][2] == 125.5
    assert saved[0][1]["tunch"] == "125.50% + loss"


def test_item_master_explains_a_mistake_beside_the_form(qtbot, monkeypatch):
    db = _StubDbManager()
    widget = ItemMasterWidget(db)
    qtbot.addWidget(widget)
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


def test_item_master_count_reads_naturally(qtbot):
    db = _StubDbManager()
    widget = ItemMasterWidget(db)
    qtbot.addWidget(widget)
    try:
        assert widget._item_count_label.text() == "2 items"
        widget.search_edit.setText("ank")
        widget.search_items()
        assert widget._item_count_label.text() == "1 match"
        widget.search_edit.setText("zzzz")
        widget.search_items()
        assert widget._item_count_label.text() == "No matches"
    finally:
        widget.deleteLater()


def test_item_master_delete_names_the_action(qtbot, confirmations):
    db = _StubDbManager()
    widget = ItemMasterWidget(db)
    qtbot.addWidget(widget)
    try:
        widget.items_table.selectRow(0)
        code = widget.code_edit.text()
        confirmations.answer("Cancel")
        widget.delete_item()
        assert confirmations.shown == [f"Delete Item: <b>Delete item {code}?</b>"]
        assert widget.code_edit.text() == code
    finally:
        widget.deleteLater()


def test_item_master_lists_codes_from_a_to_z(qtbot):
    db = _StubDbManager()
    db._rows.reverse()
    widget = ItemMasterWidget(db)
    qtbot.addWidget(widget)

    header = widget.items_table.horizontalHeader()
    assert header.sortIndicatorSection() == 0
    assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
    codes = [
        widget.items_model.row_payload(row)["code"]
        for row in range(widget.items_model.rowCount())
    ]
    assert codes == ["ITM001", "ITM002"]


def test_item_master_marks_the_field_and_keeps_its_buttons_in_place(qtbot):
    widget = ItemMasterWidget(_StubDbManager())
    qtbot.addWidget(widget)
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
    qtbot, confirmations
):
    widget = ItemMasterWidget(
        _StubDbManager(), types.SimpleNamespace(show_status_message=lambda *_: None)
    )
    qtbot.addWidget(widget)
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


def test_a_long_item_name_shows_its_start_in_the_form(qtbot):
    long_name = "Very Long Descriptive Jewellery Item Name Number 7 With Extra Words"
    db = _StubDbManager()
    db._rows[0]["name"] = long_name
    main_window = types.SimpleNamespace(show_status_message=lambda *_args: None)
    widget = ItemMasterWidget(db, main_window)
    qtbot.addWidget(widget)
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


def test_the_form_fits_a_1280x720_screen_without_scrolling(qtbot, qt_application_state):
    _configure_smoke_font(qt_application_state)
    apply_light_application_theme(qt_application_state)
    widget = ItemMasterWidget(
        _StubDbManager(),
        types.SimpleNamespace(show_status_message=lambda *_args: None),
    )
    qtbot.addWidget(widget)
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


class _CatalogDb:
    """A real item table behind the synchronous path of the item screen."""

    def __init__(self, codes):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "CREATE TABLE items(code TEXT PRIMARY KEY COLLATE NOCASE, name TEXT, "
            "purity REAL, wage_type TEXT, wage_rate REAL, tunch TEXT)"
        )
        self.page_size = 1000
        for code in codes:
            self.add_item(code, f"Item {code}", 90, "WT", 0)

    def search_items_page(self, term, *, cursor=None, limit=1000):
        del limit
        return fetch_item_catalog_page(
            self.conn.cursor(), term, page_cursor=cursor, limit=self.page_size
        )

    def add_item(self, code, name, purity, wage_type, wage_rate, tunch=None):
        self.conn.execute(
            "INSERT INTO items VALUES (?,?,?,?,?,?)",
            (code, name, purity, wage_type, wage_rate, tunch),
        )
        return True

    def get_item_by_code(self, code):
        row = self.conn.execute(
            "SELECT * FROM items WHERE code = ?", (code,)
        ).fetchone()
        return dict(row) if row else None

    def delete_item(self, code):
        self.conn.execute("DELETE FROM items WHERE code = ?", (code,))
        return True


@pytest.fixture
def catalog():
    """Build item tables and close them after the test."""
    opened = []

    def build(codes):
        opened.append(_CatalogDb(codes))
        return opened[-1]

    yield build
    for database in opened:
        database.conn.close()


def _codes(widget):
    model = widget.items_model
    return [model.row_payload(row)["code"] for row in range(model.rowCount())]


def _search(widget, text):
    widget.search_edit.setText(text)
    widget.search_items()


def test_search_lists_items_starting_with_the_term_first(qtbot, catalog):
    widget = ItemMasterWidget(catalog(["AXB", "BA1", "BZ1", "CC1"]))
    qtbot.addWidget(widget)
    header = widget.items_table.horizontalHeader()
    assert _codes(widget) == ["AXB", "BA1", "BZ1", "CC1"]

    _search(widget, "b")
    assert _codes(widget) == ["BA1", "BZ1", "AXB"]

    # Clearing the search goes back to the catalog in code order.
    _search(widget, "")
    assert _codes(widget) == ["AXB", "BA1", "BZ1", "CC1"]
    assert header.sortIndicatorSection() == 0

    # A column the user chose to sort by stays, with and without a search.
    widget.items_table.sortByColumn(0, Qt.SortOrder.DescendingOrder)
    _search(widget, "b")
    assert _codes(widget) == ["BZ1", "BA1", "AXB"]
    _search(widget, "")
    assert _codes(widget) == ["CC1", "BZ1", "BA1", "AXB"]


def test_saving_and_deleting_keep_the_search(qtbot, catalog, confirmations):
    db = catalog(["KEEP1", "OTHER1"])
    widget = ItemMasterWidget(db, types.SimpleNamespace(show_status_message=print))
    qtbot.addWidget(widget)
    _search(widget, "KEEP")

    widget.code_edit.setText("KEEP2")
    widget.name_edit.setText("Second")
    widget.purity_edit.setText("90")
    widget.add_item()
    assert widget.search_edit.text() == "KEEP"
    assert _codes(widget) == ["KEEP1", "KEEP2"]

    widget.items_table.selectRow(0)
    widget.on_item_selected()
    confirmations.always("Delete Item")
    widget.delete_item()
    assert _codes(widget) == ["KEEP2"]

    # An import reloads the list the same way.
    db.add_item("KEEP3", "Third", 90, "WT", 0)
    db.add_item("OTHER2", "Other", 90, "WT", 0)
    widget.load_items()
    assert _codes(widget) == ["KEEP2", "KEEP3"]


def test_load_more_continues_the_search_on_screen(qtbot, catalog):
    db = catalog(["AA1", "AA2", "AA3", "BB1", "BB2"])
    db.page_size = 2
    widget = ItemMasterWidget(db)
    qtbot.addWidget(widget)
    _search(widget, "AA")
    assert _codes(widget) == ["AA1", "AA2"]

    # Typed, but not searched for yet.
    widget.search_edit.setText("BB")
    widget._load_more_items()

    assert _codes(widget) == ["AA1", "AA2", "AA3"]


def test_escape_clears_a_new_item_and_one_whose_row_is_filtered_out(
    qtbot, catalog, confirmations
):
    widget = ItemMasterWidget(catalog(["AA1", "BB1"]))
    qtbot.addWidget(widget)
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
    _search(widget, "BB")
    qtbot.keyClick(widget, Qt.Key.Key_Escape)
    assert widget.code_edit.text() == ""
    assert not widget.code_edit.isReadOnly()


def test_stopping_the_workers_ends_the_search_thread_for_good(qtbot, tmp_path):
    db = DatabaseManager(str(tmp_path / "items.db"), "pass", device_secret=b"I" * 32)
    widget = ItemMasterWidget(db)
    qtbot.addWidget(widget)
    try:
        assert db.add_item("AA1", "Item", 90, "WT", 0)
        widget.search_edit.setText("AA")

        widget.shutdown_workers()
        widget.shutdown_workers()

        assert not widget._search_timer.isActive()
        qtbot.waitUntil(lambda: not widget._load_runner._thread.is_alive())
        # A reload asked for while the program closes is ignored, not an error.
        widget.load_items()
    finally:
        db.close()
