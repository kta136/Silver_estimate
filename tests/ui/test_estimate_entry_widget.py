from dataclasses import replace

import pytest
from PySide6.QtCore import QDate, QEventLoop, QSize, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QDialog,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QWidget,
)

from silverestimate.domain.estimate_entry import LoadedEstimate, SaveItem
from silverestimate.domain.estimate_models import EstimateLineCategory
from silverestimate.infrastructure.settings import SettingsKey, get_app_settings
from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.persistence.errors import StorageError
from silverestimate.ui.application_theme import apply_light_application_theme
from silverestimate.ui.estimate_entry_components.totals_panel import TotalsPanel
from silverestimate.ui.estimate_entry_logic import (
    COL_CODE,
    COL_FINE_WT,
    COL_GROSS,
    COL_ITEM_NAME,
    COL_NET_WT,
    COL_PIECES,
    COL_POLY,
    COL_PURITY,
    COL_TYPE,
    COL_WAGE_AMT,
    COL_WAGE_RATE,
)
from silverestimate.ui.print_manager import PrintManager
from tests.factories import regular_item, return_item, silver_bar_item
from tests.print_support import column_of
from tests.ui.test_history_safeguards import _draft, history_db

__all__ = ["history_db"]


def _set_row(widget, row, item):
    table = widget.item_table
    while table.rowCount() <= row:
        widget.table_controller.add_empty_row()
    table.set_cell_text(row, COL_CODE, str(item["code"]))
    if item.get("name"):
        table.set_cell_text(row, COL_ITEM_NAME, str(item["name"]))
    table.set_cell_text(row, COL_GROSS, str(item["gross"]))
    table.set_cell_text(row, COL_POLY, str(item["poly"]))
    table.set_cell_text(row, COL_PURITY, str(item["purity"]))
    table.set_cell_text(row, COL_WAGE_RATE, str(item["wage_rate"]))
    table.set_cell_text(row, COL_PIECES, str(item["pieces"]))
    net = max(0.0, float(item["gross"]) - float(item["poly"]))
    fine = net * (float(item["purity"]) / 100.0)
    wage = net * float(item["wage_rate"])

    table.set_cell_text(row, COL_NET_WT, f"{net:.2f}")
    table.set_cell_text(row, COL_FINE_WT, f"{fine:.2f}")
    table.set_cell_text(row, COL_WAGE_AMT, f"{wage:.0f}")

    # Manually set type for test
    if item.get("is_silver_bar"):
        table.set_row_category(row, EstimateLineCategory.SILVER_BAR)
    elif item.get("is_return"):
        table.set_row_category(row, EstimateLineCategory.RETURN)
    else:
        table.set_row_category(row, EstimateLineCategory.REGULAR)

    widget.totals_controller.calculate_totals()

    return table


def _pump_events(wait_ms: int = 20) -> None:
    loop = QEventLoop()
    QTimer.singleShot(wait_ms, loop.quit)
    loop.exec()


def _find_named_widget(root: QWidget, object_name: str) -> QWidget | None:
    for child in root.findChildren(QWidget):
        if child.objectName() == object_name:
            return child
    return None


def test_widget_initializes_voucher_and_empty_regular_row(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    assert widget.item_table.rowCount() >= 1
    assert widget.item_table.get_cell_text(0, COL_TYPE) == "Regular"
    assert fake_db.generate_calls == 1
    assert widget.voucher_edit.text() == "TEST123"
    table = widget.item_table
    model = table.get_model()
    for column in range(table.columnCount()):
        assert model.index(0, column).isValid()
    for column in (COL_NET_WT, COL_WAGE_AMT, COL_FINE_WT):
        assert not (model.flags(model.index(0, column)) & Qt.ItemFlag.ItemIsEditable)


def test_load_estimate_signal_connection_is_idempotent(
    make_estimate_widget, qt_app, fake_db, monkeypatch
):
    widget = make_estimate_widget(fake_db)
    load_calls = []
    monkeypatch.setattr(
        "silverestimate.ui.estimate_entry_workflow_controller.load_saved_estimate",
        lambda _db, voucher_no: load_calls.append(voucher_no),
    )

    widget.reconnect_load_estimate()
    widget.reconnect_load_estimate()
    widget.voucher_edit.returnPressed.emit()

    assert load_calls == ["TEST123"]


def test_ctrl_h_opens_estimate_history_once(make_estimate_widget, qt_app, fake_db):
    widget = make_estimate_widget(fake_db)
    history_calls = []
    widget.workflow_controller.open_history_dialog = lambda: history_calls.append(True)
    widget.show()
    widget.voucher_edit.setFocus()
    qt_app.processEvents()

    QTest.keyClick(
        widget.voucher_edit,
        Qt.Key.Key_H,
        Qt.KeyboardModifier.ControlModifier,
    )
    qt_app.processEvents()

    assert history_calls == [True]


def test_row_edit_applies_totals_without_recalc_schedule(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    table = _set_row(
        widget,
        0,
        regular_item(gross=10, poly=1, purity=92.5, wage_rate=10),
    )
    scheduled = {"count": 0}

    def _unexpected_schedule(*args, **kwargs):
        scheduled["count"] += 1
        raise AssertionError("row edit should not schedule totals")

    widget.totals_controller._schedule_totals_recalc = _unexpected_schedule

    table.set_cell_text(0, COL_GROSS, "12.0")
    widget.table_controller.handle_cell_changed(0, COL_GROSS)

    assert scheduled["count"] == 0
    assert float(widget.total_gross_label.text()) == pytest.approx(12.0)
    assert float(widget.total_net_label.text()) == pytest.approx(11.0)
    assert float(widget.total_fine_label.text()) == pytest.approx(10.175, abs=0.01)
    assert float(widget.net_wage_label.text()) == pytest.approx(110.0)
    # Deferred callbacks must not overwrite the totals applied synchronously.
    labels = (
        widget.total_gross_label,
        widget.total_net_label,
        widget.total_fine_label,
        widget.net_wage_label,
    )
    before = tuple(label.text() for label in labels)
    _pump_events(150)
    assert scheduled["count"] == 0
    assert tuple(label.text() for label in labels) == before


def test_totals_multi_row_mixed_categories(
    make_estimate_widget, qt_app, qtbot, fake_db
):
    widget = make_estimate_widget(fake_db)
    _set_row(widget, 0, regular_item(gross=10, poly=1, purity=90.0, wage_rate=10.0))

    widget.workflow_controller.toggle_return_mode()
    _set_row(widget, 1, return_item(gross=2.0, poly=0.5, purity=80.0, wage_rate=5.0))
    widget.workflow_controller.toggle_return_mode()

    widget.workflow_controller.toggle_silver_bar_mode()
    _set_row(
        widget,
        2,
        silver_bar_item(gross=3.0, poly=0.0, purity=99.9, wage_rate=2.0),
    )
    widget.workflow_controller.toggle_silver_bar_mode()

    assert widget.item_table.get_cell_text(0, COL_TYPE) == "Regular"
    assert widget.item_table.get_cell_text(1, COL_TYPE) == "Return"
    assert widget.item_table.get_cell_text(2, COL_TYPE) == "Silver Bar"

    widget.item_table.set_cell_text(0, COL_GROSS, "11.0")
    widget.table_controller.handle_cell_changed(0, COL_GROSS)
    widget.item_table.set_cell_text(1, COL_GROSS, "2.5")
    widget.table_controller.handle_cell_changed(1, COL_GROSS)
    widget.item_table.set_cell_text(2, COL_PURITY, "95.0")
    widget.table_controller.handle_cell_changed(2, COL_PURITY)
    qtbot.waitUntil(
        lambda: float(widget.total_gross_label.text()) == pytest.approx(11.0),
        timeout=500,
    )

    assert float(widget.total_gross_label.text()) == pytest.approx(11.0)
    assert float(widget.return_gross_label.text()) == pytest.approx(2.5)
    assert float(widget.bar_gross_label.text()) == pytest.approx(3.0)
    assert float(widget.net_fine_label.text()) == pytest.approx(4.55, abs=0.01)
    assert float(widget.net_wage_label.text()) == pytest.approx(84.0, abs=0.01)


def test_totals_after_row_delete(make_estimate_widget, qt_app, fake_db, monkeypatch):
    widget = make_estimate_widget(fake_db)
    _set_row(widget, 0, regular_item(gross=5.0, poly=1.0, purity=90.0, wage_rate=10.0))
    _set_row(widget, 1, regular_item(gross=4.0, poly=1.0, purity=90.0, wage_rate=10.0))
    _set_row(widget, 2, regular_item(gross=3.0, poly=1.0, purity=90.0, wage_rate=10.0))

    monkeypatch.setattr(
        "silverestimate.ui.estimate_entry_workflow_controller.QMessageBox.question",
        lambda *a, **k: QMessageBox.StandardButton.Yes,
        raising=False,
    )
    widget.item_table.setCurrentCell(1, COL_CODE)
    widget.workflow_controller.delete_current_row()

    assert widget.item_table.rowCount() >= 2
    assert float(widget.total_gross_label.text()) == pytest.approx(8.0)
    assert float(widget.total_net_label.text()) == pytest.approx(6.0)
    assert float(widget.total_fine_label.text()) == pytest.approx(5.4, abs=0.01)


def test_totals_after_apply_loaded_estimate(make_estimate_widget, qt_app, fake_db):
    widget = make_estimate_widget(fake_db)
    loaded = LoadedEstimate(
        voucher_no="V900",
        date="2026-02-14",
        silver_rate=0.0,
        note="",
        last_balance_silver=0.0,
        last_balance_amount=0.0,
        items=(
            SaveItem(
                code="REG001",
                row_number=1,
                name="Regular",
                gross=10.0,
                poly=1.0,
                net_wt=9.0,
                purity=90.0,
                wage_rate=10.0,
                pieces=0,
                wage=90.0,
                fine=8.1,
                is_return=False,
                is_silver_bar=False,
            ),
            SaveItem(
                code="RET001",
                row_number=2,
                name="Return",
                gross=2.0,
                poly=0.5,
                net_wt=1.5,
                purity=80.0,
                wage_rate=0.0,
                pieces=0,
                wage=0.0,
                fine=1.2,
                is_return=True,
                is_silver_bar=False,
            ),
        ),
    )

    assert widget.workflow_controller.apply_loaded_estimate(loaded)
    assert float(widget.total_gross_label.text()) == pytest.approx(10.0)
    assert float(widget.return_gross_label.text()) == pytest.approx(2.0)
    assert float(widget.net_fine_label.text()) == pytest.approx(6.9, abs=0.01)

    widget.item_table.set_cell_text(0, COL_GROSS, "12.0")
    widget.table_controller.handle_cell_changed(0, COL_GROSS)
    _pump_events(160)

    assert float(widget.total_gross_label.text()) == pytest.approx(12.0)
    assert float(widget.net_fine_label.text()) == pytest.approx(8.7, abs=0.01)


def test_totals_recover_after_a_failed_recalculation(
    make_estimate_widget, qt_app, fake_db, monkeypatch
):
    widget = make_estimate_widget(fake_db)
    table = _set_row(
        widget,
        0,
        regular_item(gross=10, poly=1, purity=92.5, wage_rate=10.0),
    )
    original_build = widget.totals_controller.build_totals
    failures = []

    def _fail_once(*args, **kwargs):
        if not failures:
            failures.append(True)
            raise RuntimeError("forced totals failure")
        return original_build(*args, **kwargs)

    monkeypatch.setattr(widget.totals_controller, "build_totals", _fail_once)
    table.set_cell_text(0, COL_GROSS, "11.0")
    widget.table_controller.handle_cell_changed(0, COL_GROSS)
    _pump_events(160)
    assert failures

    widget.item_table.set_cell_text(0, COL_GROSS, "12.0")
    widget.table_controller.handle_cell_changed(0, COL_GROSS)
    _pump_events(160)
    assert float(widget.total_gross_label.text()) == pytest.approx(12.0)


def test_totals_refresh_when_rows_are_replaced_with_same_count(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    _set_row(widget, 0, regular_item(gross=5.0, poly=1.0, purity=90.0, wage_rate=10.0))
    _pump_events(160)
    assert float(widget.total_gross_label.text()) == pytest.approx(5.0)

    rows = widget.item_table.get_all_rows()
    replaced = [replace(rows[0], gross=8.0, net_weight=7.0, fine_weight=6.3)] + list(
        rows[1:]
    )
    widget.item_table.replace_all_rows(replaced)
    widget.totals_controller.calculate_totals()

    assert float(widget.total_gross_label.text()) == pytest.approx(8.0)
    assert float(widget.total_fine_label.text()) == pytest.approx(6.3, abs=0.01)


def test_widget_save_and_reload(
    make_estimate_widget, qt_app, tmp_path, settings_stub, monkeypatch
):
    db_path = tmp_path / "ui" / "estimate.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    manager = DatabaseManager(
        str(db_path),
        "test-pass",
        device_secret=b"W" * 32,
    )

    manager.items_repo.add_item("REG001", "Regular", 92.5, "WT", 10)
    manager.items_repo.add_item("RET001", "Return", 80.0, "WT", 0)
    manager.items_repo.add_item("BAR001", "Bar", 99.9, "WT", 0)

    widget = make_estimate_widget(manager)
    widget.voucher_edit.setText("SAVE01")

    _set_row(widget, 0, regular_item(gross=10, poly=1, purity=92.5, wage_rate=10))

    widget.workflow_controller.toggle_return_mode()
    _set_row(widget, 1, return_item(gross=1.5, poly=0.3, purity=75.0, wage_rate=0))
    widget.workflow_controller.toggle_return_mode()

    widget.workflow_controller.toggle_silver_bar_mode()
    _set_row(widget, 2, silver_bar_item(gross=2.0, poly=0.0, purity=99.9, wage_rate=0))
    widget.workflow_controller.toggle_silver_bar_mode()

    from PySide6.QtWidgets import QMessageBox as _QtMessageBox

    class _MsgBoxStub:
        errors = []
        Yes = _QtMessageBox.StandardButton.Yes
        No = _QtMessageBox.StandardButton.No
        Ok = _QtMessageBox.StandardButton.Ok

        @staticmethod
        def warning(*args, **kwargs):
            _MsgBoxStub.errors.append(args[2])
            return _MsgBoxStub.Ok

        @staticmethod
        def information(*args, **kwargs):
            return _MsgBoxStub.Ok

        @staticmethod
        def critical(*args, **kwargs):
            _MsgBoxStub.errors.append(args[2])
            return _MsgBoxStub.Ok

        @staticmethod
        def question(*args, **kwargs):
            return _MsgBoxStub.Yes

    # Patch the correct QMessageBox
    monkeypatch.setattr(
        "silverestimate.ui.estimate_entry_workflow_controller.QMessageBox",
        _MsgBoxStub,
        raising=False,
    )

    widget.workflow_controller.print_estimate = lambda: None
    widget.save_estimate()
    assert not _MsgBoxStub.errors

    widget_loaded = make_estimate_widget(manager)
    widget_loaded.voucher_edit.setText("SAVE01")
    widget_loaded.safe_load_estimate()

    table = widget_loaded.item_table
    rows = []
    for row in range(table.rowCount()):
        code_text = table.get_cell_text(row, COL_CODE).strip()
        if code_text:
            rows.append((code_text, table.get_cell_text(row, COL_TYPE)))

    assert rows == [
        ("REG001", "Regular"),
        ("BAR001", "Silver Bar"),
        ("RET001", "Return"),
    ]

    assert float(table.get_cell_text(0, COL_NET_WT)) == pytest.approx(9.0)
    assert float(table.get_cell_text(1, COL_NET_WT)) == pytest.approx(2.0)
    assert float(table.get_cell_text(2, COL_NET_WT)) == pytest.approx(1.2)

    manager.close()


@pytest.mark.parametrize("number_fails", [False, True])
def test_after_a_save_the_last_message_is_what_the_user_needs(
    history_db, make_estimate_widget, monkeypatch, number_fails
):
    widget = make_estimate_widget(history_db)
    toasts = []
    widget.main_window.show_toast = lambda message, **_: toasts.append(message)
    widget.workflow_controller.print_estimate = lambda: None
    _draft(widget)
    if number_fails:

        def fail():
            raise StorageError("Could not find the next number")

        monkeypatch.setattr(history_db, "generate_voucher_no", fail)

    assert widget.workflow_controller.save_estimate()

    assert "DRAFT" in toasts[0]
    if number_fails:
        assert toasts[-1] == "Could not find the next number"
        assert widget.voucher_edit.text() == ""
    else:
        assert len(toasts) == 1


@pytest.mark.parametrize("include_valid_row", [True, False])
def test_invalid_save_keeps_draft_and_focuses_problem_row(
    make_estimate_widget, qt_app, fake_db, monkeypatch, include_valid_row
):
    widget = make_estimate_widget(fake_db)
    calls = []
    messages = []
    fake_db.save_estimate_atomic = lambda *args: calls.append("save") or True
    widget.workflow_controller.print_estimate = lambda: calls.append("print")
    widget.workflow_controller.clear_form = lambda **kwargs: calls.append("clear")
    for method in ("warning", "critical", "information"):
        monkeypatch.setattr(QMessageBox, method, lambda *args: messages.append(args[2]))
    widget.voucher_edit.setText("DRAFT01")
    widget.note_edit.setText("Keep this draft")
    invalid_row = 1 if include_valid_row else 0
    if include_valid_row:
        _set_row(widget, 0, regular_item())
    _set_row(widget, invalid_row, regular_item(gross=2, poly=3))
    widget._unsaved_changes = True
    before = widget.item_table.get_all_rows()

    widget.save_estimate()

    assert calls == []
    assert widget.voucher_edit.text() == "DRAFT01"
    assert widget.note_edit.text() == "Keep this draft"
    assert widget.item_table.get_all_rows() == before
    assert widget.has_unsaved_changes()
    assert widget.item_table.currentRow() == invalid_row
    assert any(
        f"Row {invalid_row + 1}" in message and "Poly" in message
        for message in messages
    )


@pytest.fixture
def previews(monkeypatch):
    """Record what each preview would show, and the form behind it."""
    shown = []

    def show(_manager, payload, host):
        shown.append((payload, host.voucher_edit.text()))

    monkeypatch.setattr(PrintManager, "show_preview", show)
    return shown


def _live_estimate(widget):
    widget.voucher_edit.setText("LIVE001")
    widget.date_edit.setDate(QDate(2026, 2, 14))
    widget.note_edit.setText("Unsaved note")
    _set_row(
        widget,
        0,
        regular_item(gross=10, poly=1, purity=92.5, wage_rate=10),
    )


def test_print_estimate_uses_current_unsaved_state(
    make_estimate_widget, qtbot, fake_db, previews
):
    widget = make_estimate_widget(fake_db)
    _live_estimate(widget)

    widget.print_estimate()
    qtbot.waitUntil(lambda: bool(previews))

    report = previews[0][0].report
    assert report.left == "Voucher: LIVE001"
    assert report.note == "Unsaved note"
    assert [section.title for section in report.sections] == ["REGULAR GOODS"]
    assert column_of(report.sections[0], "Item Name")[0] == "Regular Item"
    assert column_of(report.sections[0], "Net Wt (g)")[0] == "9"


def test_the_preview_keeps_the_estimate_while_the_form_starts_anew(
    make_estimate_widget, qtbot, fake_db, previews
):
    # Save opens the preview and then clears the form for the next estimate.
    widget = make_estimate_widget(fake_db)
    _live_estimate(widget)

    widget.print_estimate()
    widget.workflow_controller.clear_form(confirm=False)
    assert previews == []
    qtbot.waitUntil(lambda: bool(previews))

    payload, voucher_behind = previews[0]
    assert payload.report.left == "Voucher: LIVE001"
    assert voucher_behind != "LIVE001"


def test_asking_again_before_the_preview_opens_changes_nothing(
    make_estimate_widget, qtbot, fake_db, previews, monkeypatch
):
    # Ctrl+P right after a save finds the form empty already.
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *args: pytest.fail(f"Unexpected: {args[2]}")
    )
    widget = make_estimate_widget(fake_db)
    _live_estimate(widget)

    widget.print_estimate()
    widget.workflow_controller.clear_form(confirm=False)
    widget.print_estimate()
    qtbot.waitUntil(lambda: bool(previews))
    qtbot.wait(20)

    assert [payload.report.left for payload, _voucher in previews] == [
        "Voucher: LIVE001"
    ]


def test_no_preview_opens_once_the_screen_is_closing(
    make_estimate_widget, qtbot, fake_db, previews
):
    widget = make_estimate_widget(fake_db)
    _live_estimate(widget)

    widget.print_estimate()
    widget.stop_background_work()
    qtbot.wait(20)

    assert previews == []


def test_populate_row_updates_code_cell(make_estimate_widget, qt_app, fake_db):
    widget = make_estimate_widget(fake_db)
    table = widget.item_table
    if table.rowCount() == 0:
        widget.table_controller.add_empty_row()

    table.set_cell_text(0, COL_CODE, "old-code")
    widget.table_controller._get_table_adapter().populate_row(
        0,
        {"code": "new123", "name": "New Item", "purity": 91.6, "wage_rate": 10.0},
    )

    assert table.get_cell_text(0, COL_CODE) == "NEW123"
    assert table.get_cell_text(0, COL_ITEM_NAME) == "New Item"
    assert table.get_cell_text(0, COL_PURITY) == "91.60"
    assert table.get_cell_text(0, COL_WAGE_RATE) == "10.00"
    assert table.get_row_state(0).code == "NEW123"


def test_an_unknown_code_is_replaced_by_the_item_chosen_for_it(
    make_estimate_widget, qt_app, fake_db, monkeypatch
):
    widget = make_estimate_widget(fake_db)
    captured = {}

    class _DialogStub:
        def __init__(self, db_manager, search_term, parent=None):
            captured["db_manager"] = db_manager
            captured["search_term"] = search_term
            captured["parent"] = parent

        def exec(self):
            return answer

        def get_selected_item(self):
            return {
                "code": "ALT001",
                "name": "Alt Item",
                "purity": 91.6,
                "wage_type": "WT",
                "wage_rate": 10.0,
            }

    monkeypatch.setattr(
        "silverestimate.ui.estimate_entry_table_controller.ItemSelectionDialog",
        _DialogStub,
    )

    fake_db.get_item_by_code = lambda code: None
    del widget.table_controller.fill_from_code

    answer = QDialog.DialogCode.Rejected
    assert widget.table_controller.fill_from_code(0, "BAD") is False
    assert widget.item_table.get_cell_text(0, COL_CODE) == ""

    answer = QDialog.DialogCode.Accepted
    assert widget.table_controller.fill_from_code(0, "BAD") is True
    assert captured["db_manager"] is widget.db_manager
    assert captured["search_term"] == "BAD"
    assert captured["parent"] is widget
    assert widget.item_table.get_cell_text(0, COL_CODE) == "ALT001"


def test_a_failed_item_lookup_is_not_an_unknown_code(make_estimate_widget, fake_db):
    widget = make_estimate_widget(fake_db)
    del widget.table_controller.fill_from_code
    asked = []
    widget.table_controller._choose_item = lambda code: asked.append(code)

    def fail(_code):
        raise StorageError("database failure")

    fake_db.get_item_by_code = fail

    with pytest.raises(StorageError, match="database failure"):
        widget.table_controller.fill_from_code(0, "REG")

    # Choosing another item would answer a question nobody asked.
    assert asked == []


@pytest.mark.parametrize(
    "wage_type,stored_pieces,expected_pieces", [("WT", 7, 7), ("PC", 0, 0)]
)
def test_apply_loaded_estimate_preserves_pieces(
    make_estimate_widget, wage_type, stored_pieces, expected_pieces, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    loaded = LoadedEstimate(
        voucher_no="V001",
        date="2026-02-14",
        silver_rate=100.0,
        note="",
        last_balance_silver=0.0,
        last_balance_amount=0.0,
        items=(
            SaveItem(
                code=f"{wage_type}001",
                row_number=1,
                name=f"{wage_type} Item",
                gross=10.0,
                poly=1.0,
                net_wt=9.0,
                purity=92.5,
                wage_rate=10.0,
                pieces=stored_pieces,
                wage_type=wage_type,
                wage=90.0,
                fine=8.33,
                is_return=False,
                is_silver_bar=False,
            ),
        ),
    )

    assert widget.workflow_controller.apply_loaded_estimate(loaded)
    table = widget.item_table
    assert table.get_cell_text(0, COL_PIECES) == str(expected_pieces)
    pieces_index = table.get_model().index(0, COL_PIECES)
    assert bool(table.get_model().flags(pieces_index) & Qt.ItemFlag.ItemIsEditable) == (
        wage_type == "PC"
    )


def test_totals_panel_stays_right_of_the_table(
    make_estimate_widget, qt_app, fake_db, settings_stub
):
    # Older versions could move the panel; a saved choice no longer applies.
    get_app_settings().set("ui/estimate_totals_position", "bottom")
    widget = make_estimate_widget(fake_db)
    splitter = widget._content_splitter

    assert splitter.orientation() == Qt.Orientation.Horizontal
    assert splitter.widget(0) is widget.item_table.parentWidget()
    assert splitter.widget(1) is widget.totals_panel


@pytest.fixture(params=[False, True], ids=["default-theme", "application-theme"])
def entry_theme(qt_application_state, request):
    if request.param:
        apply_light_application_theme(qt_application_state)


def test_live_rate_sits_beside_the_silver_rate(
    make_estimate_widget, qt_app, fake_db, entry_theme
):
    widget = make_estimate_widget(fake_db)
    widget.resize(1280, 800)
    widget.show()
    qt_app.processEvents()

    toolbar = widget.toolbar
    live_rate_card = widget.secondary_actions.live_rate_container

    # The live rate is a field next to the silver rate.
    assert live_rate_card.parent() is toolbar
    assert toolbar.layout().indexOf(live_rate_card) >= 0
    assert widget.secondary_actions.live_rate_title_label.text() == "Live rate"
    rate_spin = toolbar.silver_rate_spin
    card_top = live_rate_card.mapTo(toolbar, live_rate_card.rect().topLeft())
    spin_top = rate_spin.mapTo(toolbar, rate_spin.rect().topLeft())
    assert card_top.x() > spin_top.x() + rate_spin.width() - 2
    assert widget.refresh_rate_button.width() <= 38
    assert widget.live_rate_value_label.width() >= (
        widget.live_rate_value_label.fontMetrics().horizontalAdvance("₹ 128.40 /g")
    )
    assert (
        widget.live_rate_value_label.geometry().top()
        > widget.secondary_actions.live_rate_title_label.geometry().bottom()
    )
    assert (
        abs(
            widget.live_rate_value_label.geometry().center().y()
            - widget.refresh_rate_button.geometry().center().y()
        )
        <= 2
    )
    assert widget.refresh_rate_button.iconSize() == QSize(14, 14)
    assert widget.live_rate_value_label.font().pointSize() == widget.font().pointSize()


def test_side_panel_holds_voucher_fields_and_status_line(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    widget.resize(1280, 800)
    widget.show()
    qt_app.processEvents()

    # The voucher fields and mode switch live in the side panel.
    assert widget.toolbar.parent() is widget.totals_panel._sidebar_top_host
    assert widget.toolbar.isVisible()
    assert widget.toolbar.mode_selector.isVisible()
    assert _find_named_widget(widget, "EstimateHeaderContainer") is None
    shortcuts = widget.status_line_label.text()
    # Save/Print shortcuts show on their buttons; the status line keeps F1.
    for label in ("Rows:", "Last saved:", "F1 Shortcuts"):
        assert label in shortcuts
    assert widget.save_button.text() == "Save  Ctrl+S"
    for stale_label in ("F2:", "Ins:", "Del:", "F9:"):
        assert stale_label not in shortcuts
    # Above the table there is only the Save/Print/New strip, and only
    # because this widget has no main-window menu bar to put it in.
    assert widget.command_strip.isVisible()
    assert widget.item_table.viewport().height() >= 680


def test_mode_buttons_switch_entry_mode_and_follow_shortcuts(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    widget.show()
    qt_app.processEvents()
    toolbar = widget.toolbar

    toolbar.mode_buttons.button(1).click()
    qt_app.processEvents()
    assert widget.return_toggle_button.isChecked()
    assert toolbar.mode_index() == 1

    widget.silver_bar_toggle_button.click()
    qt_app.processEvents()
    assert not widget.return_toggle_button.isChecked()
    assert toolbar.mode_index() == 2

    toolbar.mode_buttons.button(0).click()
    qt_app.processEvents()
    assert not widget.silver_bar_toggle_button.isChecked()
    assert toolbar.mode_index() == 0


def test_totals_section_order_sync_and_persistence(
    make_estimate_widget, qt_app, fake_db, settings_stub
):
    widget = make_estimate_widget(fake_db)
    new_order = ["silver_bar", "return", "regular", "totals"]
    expected_order = TotalsPanel.normalize_section_order(new_order)
    widget.layout_controller._apply_totals_section_order(new_order, persist=True)

    assert widget.totals_panel.section_order() == expected_order
    assert get_app_settings().get_text(
        SettingsKey.UI_ESTIMATE_TOTALS_SECTION_ORDER
    ) == ",".join(expected_order)

    widget_loaded = make_estimate_widget(fake_db)
    assert widget_loaded.totals_panel.section_order() == expected_order


def test_column_width_auto_fits_content_expand_and_shrink(
    make_estimate_widget, qt_app, fake_db, settings_stub
):
    widget = make_estimate_widget(fake_db)
    table = widget.item_table
    col = COL_ITEM_NAME

    table.set_cell_text(0, col, "A")
    widget.layout_controller.fit_columns()
    base_width = table.columnWidth(col)

    table.set_cell_text(0, col, "Very Long Item Name For Dynamic Width Testing 12345")
    widget.layout_controller.fit_columns()
    expanded_width = table.columnWidth(col)

    table.set_cell_text(0, col, "AB")
    widget.layout_controller.fit_columns()
    shrink_width = table.columnWidth(col)

    assert expanded_width > base_width
    assert shrink_width < expanded_width


def test_columns_uses_native_stretch_for_item_name(
    make_estimate_widget, qt_app, fake_db, settings_stub
):
    widget = make_estimate_widget(fake_db)
    widget.resize(2000, 900)
    widget.show()
    qt_app.processEvents()
    widget.layout_controller._auto_stretch_item_name()
    header = widget.item_table.horizontalHeader()
    assert header.sectionResizeMode(COL_ITEM_NAME) == QHeaderView.ResizeMode.Stretch
    assert header.sectionResizeMode(COL_CODE) == QHeaderView.ResizeMode.Fixed


def test_columns_prioritizes_item_weights_over_wage_and_pieces(
    make_estimate_widget, qt_app, fake_db, settings_stub
):
    widget = make_estimate_widget(fake_db)
    table = widget.item_table
    assert table.columnWidth(COL_PIECES) < table.columnWidth(COL_GROSS)
    assert table.columnWidth(COL_WAGE_RATE) < table.columnWidth(COL_NET_WT)
    assert table.columnWidth(COL_WAGE_AMT) < table.columnWidth(COL_FINE_WT)


def test_columns_expands_fixed_column_when_edit_content_grows(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    table = widget.item_table
    base_width = table.columnWidth(COL_CODE)

    table.set_cell_text(0, COL_CODE, "LONG-CODE-123456789")
    widget.table_controller.handle_cell_changed(0, COL_CODE)
    widget.layout_controller._ensure_column_can_fit_content(COL_CODE)

    assert table.columnWidth(COL_CODE) > base_width


def test_numeric_cell_editor_is_right_aligned_and_selects_text(
    make_estimate_widget, qtbot, fake_db
):
    widget = make_estimate_widget(fake_db)
    widget.item_table.set_cell_text(0, COL_GROSS, "1234567.5")
    assert widget.item_table.get_cell_text(0, COL_GROSS) == "12,34,567.50"
    widget.item_table.setCurrentCell(0, COL_GROSS)
    assert widget.item_table.begin_cell_edit(0, COL_GROSS)
    qtbot.waitUntil(
        lambda: widget.item_table.findChild(QLineEdit) is not None, timeout=1000
    )
    editor = widget.item_table.findChild(QLineEdit)
    assert editor is not None
    model_font = widget.item_table.get_model().data(
        widget.item_table.get_model().index(0, COL_GROSS), Qt.ItemDataRole.FontRole
    )
    assert model_font is not None
    assert bool(editor.alignment() & Qt.AlignmentFlag.AlignRight)
    assert editor.font().key() == model_font.key()
    assert editor.text() == "1234567.5"
    assert editor.selectedText() == "1234567.5"


def test_numeric_helpers_read_raw_values_when_display_is_grouped(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    table = widget.item_table
    table.set_cell_text(0, COL_GROSS, "1234567.5")
    table.set_cell_text(0, COL_PIECES, "123456")

    assert table.get_cell_text(0, COL_GROSS) == "12,34,567.50"
    assert table.get_cell_text(0, COL_PIECES) == "1,23,456"
    assert table.get_cell_edit_text(0, COL_GROSS) == "1234567.5"
    assert table.get_cell_edit_text(0, COL_PIECES) == "123456"


def test_table_edit_pipeline_invokes_handle_cell_changed_once(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    calls = []
    widget.table_controller.handle_cell_changed = lambda row, col: calls.append(
        (row, col)
    )
    model = widget.item_table.get_model()
    index = model.index(0, COL_GROSS)
    assert model.setData(index, "12.5", Qt.ItemDataRole.EditRole)
    assert calls == [(0, COL_GROSS)]


def test_calculate_wage_uses_row_wage_type_without_repository_lookup(
    make_estimate_widget, qt_app, fake_db
):
    widget = make_estimate_widget(fake_db)
    table = widget.item_table
    if table.rowCount() == 0:
        widget.table_controller.add_empty_row()

    repo_calls = []
    fake_db.get_item_by_code = lambda code: (
        repo_calls.append(code)
        or {
            "wage_type": "WT",
            "wage_rate": 1.0,
        }
    )

    model = table.get_model()
    model.set_row_wage_type(0, "PC")

    table.set_cell_text(0, COL_CODE, "PC001")
    table.set_cell_text(0, COL_GROSS, "10")
    table.set_cell_text(0, COL_POLY, "2")
    table.set_cell_text(0, COL_PURITY, "90")
    table.set_cell_text(0, COL_WAGE_RATE, "5")
    table.set_cell_text(0, COL_PIECES, "3")

    assert float(table.get_cell_text(0, COL_WAGE_AMT)) == pytest.approx(15.0)
    assert repo_calls == []


def test_totals_recalc_is_debounced(make_estimate_widget, qt_app, qtbot, fake_db):
    widget = make_estimate_widget(fake_db)
    calls = []
    original_apply = widget.apply_totals

    def _capture_apply(totals):
        calls.append(totals)
        original_apply(totals)

    widget.apply_totals = _capture_apply  # type: ignore[method-assign]
    _pump_events(40)
    calls.clear()

    widget.totals_controller._schedule_totals_recalc(delay_ms=10)
    widget.totals_controller._schedule_totals_recalc(delay_ms=10)
    widget.totals_controller._schedule_totals_recalc(delay_ms=10)
    qtbot.waitUntil(lambda: len(calls) == 1, timeout=500)

    assert len(calls) == 1


def test_table_header_fits_its_labels_at_every_text_size(make_estimate_widget, fake_db):
    from PySide6.QtGui import QFont, QFontMetrics

    widget = make_estimate_widget(fake_db)
    header = widget.item_table.horizontalHeader()
    for size in (9, 11, 14, 16):
        assert widget.layout_controller.apply_table_font_size(size)
        bold = QFont(header.font())
        bold.setBold(True)
        # 4 px above and below the label, and the bottom border.
        assert header.height() >= QFontMetrics(bold).height() + 9


def test_right_click_menu_offers_the_same_undo_as_the_more_menu(
    make_estimate_widget, fake_db
):
    widget = make_estimate_widget(fake_db)

    assert widget.item_table.undo_row_action is widget.command_undo_row_action
    assert not widget.item_table.undo_row_action.isEnabled()
