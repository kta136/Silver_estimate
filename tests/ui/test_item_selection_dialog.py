import pytest
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QLabel, QPushButton

from silverestimate.persistence.errors import StorageError
from silverestimate.ui.item_selection_dialog import ItemSelectionDialog


class _FakeDb:
    def __init__(self, items):
        self._items = list(items)
        self.calls = []

    def search_items_for_selection(self, search_term, limit=500):
        self.calls.append((search_term, limit))
        query = (search_term or "").strip().upper()
        if not query:
            rows = sorted(self._items, key=lambda row: str(row["code"]).upper())
        else:
            scored = []
            for row in self._items:
                code = str(row.get("code", "")).upper()
                name = str(row.get("name", "")).upper()
                if code.startswith(query):
                    rank = 0
                elif name.startswith(query):
                    rank = 1
                elif query in code:
                    rank = 2
                elif query in name:
                    rank = 3
                else:
                    continue
                scored.append((rank, code, row))
            scored.sort(key=lambda entry: (entry[0], entry[1]))
            rows = [entry[2] for entry in scored]
        truncated = len(rows) > int(limit)
        return rows[: int(limit)], truncated


@pytest.fixture()
def sample_items():
    return [
        {
            "code": "BAD2",
            "name": "Metal Ring",
            "purity": 75.0,
            "wage_type": "WT",
            "wage_rate": 20.0,
        },
        {
            "code": "AD01",
            "name": "Classic Chain",
            "purity": 91.5,
            "wage_type": "WT",
            "wage_rate": 12.5,
        },
        {
            "code": "ZZ10",
            "name": "Adorn Pendant",
            "purity": 88.0,
            "wage_type": "PC",
            "wage_rate": 3.0,
        },
        {
            "code": "AXAD",
            "name": "Roadline Anklet",
            "purity": 80.0,
            "wage_type": "WT",
            "wage_rate": 9.75,
        },
    ]


def _make_dialog(qtbot, items, term="AD"):
    dialog = ItemSelectionDialog(_FakeDb(items), term)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.isVisible(), timeout=1000)
    return dialog


def _visible_codes(dialog):
    return [
        dialog.items_model.data(
            dialog.items_model.index(row, 0), Qt.ItemDataRole.DisplayRole
        )
        for row in range(dialog.items_model.rowCount())
    ]


def _select_row(dialog, row):
    index = dialog.items_model.index(row, 0)
    dialog.items_table.setCurrentIndex(index)
    dialog.items_table.selectionModel().select(
        index,
        QItemSelectionModel.SelectionFlag.ClearAndSelect
        | QItemSelectionModel.SelectionFlag.Rows,
    )


def test_opens_prefilled_and_focuses_search(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="ad")
    label_texts = {label.text() for label in dialog.findChildren(QLabel)}
    assert dialog.search_edit.text() == "ad"
    assert "Select Matching Item" in label_texts
    assert dialog.subtitle_label.text() == (
        "Code 'ad' was not an exact match. Select the closest item."
    )
    assert dialog.minimumWidth() <= 700
    assert dialog.items_table.verticalHeader().isVisible() is False
    assert dialog.detail_code.objectName() == "ItemSelectionValueLabel"
    assert "QMenu::item:selected" in dialog.styleSheet()
    dialog._focus_search()
    assert dialog.search_edit.selectedText().lower() == "ad"


def test_ranking_prefers_prefix_then_contains(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="AD")
    codes = _visible_codes(dialog)
    assert codes == ["AD01", "ZZ10", "AXAD", "BAD2"]


def test_empty_search_shows_all_sorted_by_code(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="")
    codes = _visible_codes(dialog)
    assert codes == sorted(codes)
    assert dialog.result_count_label.text() == "4 matches"


def test_no_match_state_is_visible_and_select_disabled(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="NOTHING")
    assert dialog.items_model.rowCount() == 0
    assert dialog.empty_label.isVisible()
    assert dialog.select_button.isEnabled() is False


def test_enter_in_search_accepts_first_visible_match(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="AD")
    dialog.search_edit.setFocus()
    QTest.keyClick(dialog.search_edit, Qt.Key.Key_Return)

    qtbot.waitUntil(
        lambda: dialog.result() == QDialog.DialogCode.Accepted, timeout=1000
    )
    picked = dialog.get_selected_item()
    assert picked is not None
    assert picked["code"] == "AD01"


def test_enter_chooses_from_what_was_just_typed(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="")
    dialog.search_edit.setText(sample_items[-1]["code"])
    QTest.keyClick(dialog.search_edit, Qt.Key.Key_Return)
    assert dialog.result() == dialog.DialogCode.Accepted
    assert dialog.get_selected_item()["code"] == sample_items[-1]["code"]


def test_enter_on_cancel_cancels(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items)
    dialog.show()
    cancel = next(
        button
        for button in dialog.findChildren(QPushButton)
        if button.text() == "Cancel"
    )
    accepted = []
    dialog.accepted.connect(lambda: accepted.append(True))
    cancel.setFocus()
    QTest.keyClick(cancel, Qt.Key.Key_Return)
    assert accepted == []
    assert not dialog.isVisible()


def test_enter_on_a_result_chooses_it(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="")
    dialog.show()
    _select_row(dialog, 1)
    expected = _visible_codes(dialog)[1]
    dialog.items_table.setFocus()
    QTest.keyClick(dialog.items_table, Qt.Key.Key_Return)
    assert dialog.result() == dialog.DialogCode.Accepted
    assert dialog.get_selected_item()["code"] == expected


def test_double_click_accepts_and_returns_payload(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="AD")
    _select_row(dialog, 1)
    dialog.items_table.doubleClicked.emit(dialog.items_model.index(1, 0))

    qtbot.waitUntil(
        lambda: dialog.result() == QDialog.DialogCode.Accepted, timeout=1000
    )
    picked = dialog.get_selected_item()
    assert picked is not None
    assert set(picked.keys()) == {
        "code",
        "name",
        "purity",
        "wage_type",
        "wage_rate",
    }
    assert picked["code"] == "ZZ10"
    assert picked["wage_type"] == "PC"
    assert isinstance(picked["purity"], float)
    assert isinstance(picked["wage_rate"], float)


def test_selection_updates_detail_panel(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="AD")
    _select_row(dialog, 2)

    qtbot.waitUntil(lambda: dialog.detail_code.text() == "AXAD", timeout=1000)
    assert dialog.detail_name.text() == "Roadline Anklet"
    assert dialog.detail_purity.text() == "80.00"
    assert dialog.detail_wage_type.text() == "Per gram"
    assert dialog.detail_wage_rate.text() == "9.75"


def test_down_arrow_in_search_moves_focus_to_results(qtbot, sample_items):
    dialog = _make_dialog(qtbot, sample_items, term="AD")
    dialog.search_edit.setFocus()
    QTest.keyClick(dialog.search_edit, Qt.Key.Key_Down)

    qtbot.waitUntil(
        lambda: dialog.items_table.currentIndex().row() >= 0,
        timeout=1000,
    )


def test_fast_search_provider_limits_visible_rows(qtbot):
    items = [
        {
            "code": f"C{i:04d}",
            "name": f"Item {i:04d}",
            "purity": 90.0,
            "wage_type": "WT",
            "wage_rate": 10.0,
        }
        for i in range(520)
    ]
    db = _FakeDb(items)
    dialog = ItemSelectionDialog(db, "")
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.isVisible(), timeout=1000)

    assert dialog.items_model.rowCount() == 500
    assert dialog.result_count_label.text() == "500+ matches"
    assert "Showing top 500 matches" in dialog.hint_label.text()
    assert db.calls


def test_a_failed_search_is_not_reported_as_no_matches(
    qtbot, sample_items, monkeypatch
):
    dialog = _make_dialog(qtbot, sample_items, term="AD")

    def fail(*_args, **_kwargs):
        raise StorageError("disk stopped answering")

    with monkeypatch.context() as failing:
        failing.setattr(dialog.db_manager, "search_items_for_selection", fail)
        dialog.search_edit.setText("ZZ")
        QTest.keyClick(dialog.search_edit, Qt.Key.Key_Return)

    # Enter must not choose one of the items found by the search before.
    assert dialog.isVisible()
    assert dialog.items_model.rowCount() == 0
    assert dialog.empty_label.text() == "disk stopped answering"
    assert not dialog.select_button.isEnabled()

    dialog.search_edit.setText("NOTHING")
    dialog._apply_filter_now()
    assert dialog.empty_label.text().startswith("No matches found")
