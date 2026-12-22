"""Finding, opening and deleting saved estimates, against a real database."""

import pytest
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QDialog, QPushButton

from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.persistence.errors import RefusedError, StorageError
from silverestimate.ui.estimate_history import EstimateHistoryDialog
from tests.factories import estimate_totals, regular_item

TODAY = QDate.currentDate()


def _save(db, voucher, days_from_today):
    date = TODAY.addDays(days_from_today).toString("yyyy-MM-dd")
    db.save_estimate_atomic(
        voucher, date, 100, [regular_item(code="REG")], [], estimate_totals()
    )


@pytest.fixture
def db(tmp_path):
    database = DatabaseManager(
        str(tmp_path / "history.db"), "test-pass", device_secret=b"H" * 32
    )
    database.add_item("REG", "Regular", 90, "WT", 10)
    # Two old ones, one of today, one dated ahead.
    for voucher, days in (("1", -40), ("2", -20), ("3", 0), ("4", 1)):
        _save(database, voucher, days)
    yield database
    database.close()


@pytest.fixture
def dialog(qtbot, db):
    window = EstimateHistoryDialog(db)
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    qtbot.waitExposed(window)
    _loaded(qtbot, window)
    yield window
    window.close()


def _loaded(qtbot, dialog):
    qtbot.waitUntil(lambda: not dialog._loading)


def _vouchers(dialog):
    model = dialog.estimates_model
    return sorted(model.row_payload(row).voucher_no for row in range(model.rowCount()))


def _dates(dialog):
    return dialog.date_from.date(), dialog.date_to.date()


def _select(dialog, voucher):
    model = dialog.estimates_model
    dialog.estimates_table.selectRow(
        next(
            row
            for row in range(model.rowCount())
            if model.row_payload(row).voucher_no == voucher
        )
    )


def _press(dialog, text):
    next(
        button for button in dialog.findChildren(QPushButton) if button.text() == text
    ).click()


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_in_the_voucher_box_searches_all_dates(dialog, qtbot, key):
    before = _dates(dialog)
    dialog.voucher_search.setFocus()
    qtbot.keyClicks(dialog.voucher_search, "1")

    qtbot.keyClick(dialog.voucher_search, key)
    _loaded(qtbot, dialog)

    # Today's button must not have been pressed: "1" is forty days old.
    assert _vouchers(dialog) == ["1"]
    assert _dates(dialog) == before
    assert dialog.isVisible()


def test_enter_in_a_date_box_searches_the_dates(dialog, qtbot):
    dialog.date_from.setDate(TODAY.addDays(-25))
    dialog.date_to.setDate(TODAY)
    dialog.date_to.setFocus()

    qtbot.keyClick(dialog.date_to, Qt.Key.Key_Return)
    _loaded(qtbot, dialog)

    assert _vouchers(dialog) == ["2", "3"]
    assert _dates(dialog) == (TODAY.addDays(-25), TODAY)


def test_enter_on_an_estimate_opens_it(dialog, qtbot):
    _select(dialog, "2")
    dialog.estimates_table.setFocus()

    qtbot.keyClick(dialog.estimates_table, Qt.Key.Key_Return)

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.selected_voucher == "2"


def test_every_estimate_is_shown_at_first_and_by_all_dates(dialog, qtbot):
    # "4" is dated tomorrow.
    assert _vouchers(dialog) == ["1", "2", "3", "4"]
    assert _dates(dialog) == (TODAY.addDays(-40), TODAY.addDays(1))

    _press(dialog, "Today")
    _loaded(qtbot, dialog)
    assert _vouchers(dialog) == ["3"]
    assert _dates(dialog) == (TODAY, TODAY)

    _press(dialog, "All Dates")
    _loaded(qtbot, dialog)
    assert _vouchers(dialog) == ["1", "2", "3", "4"]
    assert _dates(dialog) == (TODAY.addDays(-40), TODAY.addDays(1))


def test_choosing_a_date_leaves_all_dates(dialog, qtbot):
    dialog.date_to.setDate(TODAY)
    dialog.load_estimates()
    _loaded(qtbot, dialog)

    assert _vouchers(dialog) == ["1", "2", "3"]


def test_refreshing_keeps_the_selected_estimate(dialog, qtbot):
    _select(dialog, "2")

    # Twice at once: the second starts while the table is still empty.
    dialog.load_estimates()
    dialog.load_estimates()
    _loaded(qtbot, dialog)

    assert dialog.get_selected_voucher() == "2"


def test_deleted_vouchers_are_remembered(dialog, qtbot, db, confirmations, monkeypatch):
    assert dialog.deleted_vouchers == set()

    _select(dialog, "2")
    confirmations.always("Delete Estimate")
    shown = []

    def refuse(_voucher):
        raise RefusedError("its silver bars were issued")

    with monkeypatch.context() as failing:
        failing.setattr(db, "delete_single_estimate", refuse)
        failing.setattr(
            "silverestimate.ui.estimate_history.QMessageBox.warning",
            lambda *args: shown.append(args[1:]),
        )
        dialog.delete_selected_estimate()
    assert dialog.deleted_vouchers == set()
    assert "its silver bars were issued" in shown[0][1]

    dialog.delete_selected_estimate()
    _loaded(qtbot, dialog)
    assert dialog.deleted_vouchers == {"2"}
    assert _vouchers(dialog) == ["1", "3", "4"]


def test_printing_tells_a_failed_read_from_a_missing_estimate(
    dialog, qtbot, db, monkeypatch
):
    _select(dialog, "2")
    shown = []
    monkeypatch.setattr(
        "silverestimate.ui.estimate_history.QMessageBox.warning",
        lambda *args: shown.append(args[2]),
    )

    def fail(_voucher):
        raise StorageError("disk stopped answering")

    monkeypatch.setattr(db, "get_estimate_by_voucher", fail)
    dialog.print_estimate()
    monkeypatch.setattr(db, "get_estimate_by_voucher", lambda _voucher: None)
    dialog.print_estimate()

    failed, missing = shown
    assert "disk stopped answering" in failed
    assert "disk stopped answering" not in missing
