"""History correctness and lifecycle checks using the real encrypted database."""

import threading
import time
from dataclasses import replace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtWidgets import QDialog, QMessageBox
from shiboken6 import isValid

from silverestimate.domain.estimate_entry import EstimateEntryRowState
from silverestimate.domain.estimate_models import EstimateLineCategory
from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.ui.estimate_entry_totals_controller import (
    EstimateEntryTotalsController,
)
from silverestimate.ui.estimate_history import EstimateHistoryDialog


def _snapshot_totals(widget):
    snapshot = widget.workflow_controller._capture_snapshot()
    return EstimateEntryTotalsController.build_totals(
        snapshot.rows,
        silver_rate=snapshot.silver_rate,
        last_balance_silver=snapshot.last_balance_silver,
        last_balance_amount=snapshot.last_balance_amount,
    )


def _bars_for(db, voucher_no):
    return [
        bar
        for bar in db.get_silver_bars(estimate_voucher_no=voucher_no)
        if bar["estimate_voucher_no"] == voucher_no
    ]


@pytest.fixture
def history_db(tmp_path):
    db = DatabaseManager(
        str(tmp_path / "history.db"), "test-pass", device_secret=b"H" * 32
    )
    for code in ("REG", "RET", "BAR"):
        db.add_item(code, code, 90, "WT", 10)
    yield db
    db.close()


def _draft(widget):
    widget.voucher_edit.setText("DRAFT")
    widget.note_edit.setText("Keep the draft")
    widget.item_table.replace_all_rows(
        [
            EstimateEntryRowState(
                code="REG",
                name="Regular",
                gross=10,
                net_weight=10,
                purity=90,
                fine_weight=9,
                wage_rate=10,
                wage_amount=100,
            ),
        ]
    )
    widget._set_unsaved(True, force=True)


@pytest.mark.parametrize(
    "balance_silver,balance_amount,rate", [(2, 50, 100), (-2, -50, 100), (2, -50, 0)]
)
def test_saved_entry_and_history_totals_include_both_balances(
    qtbot, history_db, make_estimate_widget, balance_silver, balance_amount, rate
):
    from silverestimate.services.estimate_entry_persistence import (
        EstimateEntryPersistenceService,
        load_saved_estimate,
    )

    widget = make_estimate_widget(history_db)
    _draft(widget)
    regular = widget.item_table.get_all_rows()[0]
    widget.item_table.replace_all_rows(
        [
            regular,
            replace(
                regular,
                code="RET",
                line_key="return-line",
                category=EstimateLineCategory.RETURN,
                fine_weight=2,
                wage_amount=20,
            ),
            replace(
                regular,
                code="BAR",
                line_key="bar-line",
                category=EstimateLineCategory.SILVER_BAR,
                fine_weight=1,
                wage_amount=0,
            ),
        ]
    )
    widget.last_balance_silver = balance_silver
    widget.last_balance_amount = balance_amount
    widget.silver_rate_spin.setValue(rate)
    service = EstimateEntryPersistenceService(
        widget.workflow_controller._capture_snapshot()
    )
    outcome, _ = service.execute_save(
        voucher_no="1",
        date="2026-09-05",
        note="Balances",
        database=history_db,
    )
    assert outcome.success
    expected = ((6 + balance_silver) * rate if rate > 0 else 0) + 80 + balance_amount
    dialog = EstimateHistoryDialog(history_db)
    try:
        qtbot.waitUntil(lambda: dialog.estimates_model.rowCount() == 1)
        row = dialog.estimates_model.row_payload(0)
        assert row.grand_total == pytest.approx(expected)
        assert (
            history_db.get_estimate_by_voucher("1")["header"]["last_balance_silver"]
            == balance_silver
        )
        loaded = load_saved_estimate(history_db, "1")
        assert widget.workflow_controller.apply_loaded_estimate(loaded)
        assert _snapshot_totals(widget).grand_total == pytest.approx(expected)
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize(
    "choice,valid",
    [("Cancel", True), ("Discard", True), ("Save", True), ("Save", False)],
)
def test_history_choice_preserves_or_saves_draft_before_replacing(
    qtbot, history_db, make_estimate_widget, monkeypatch, confirmations, choice, valid
):
    widget = make_estimate_widget(history_db)
    _draft(widget)
    if not valid:
        row = widget.item_table.get_all_rows()[0]
        widget.item_table.replace_all_rows([replace(row, poly=20)])
    before = widget.item_table.get_all_rows()
    history_db.save_estimate_atomic(
        "TARGET", "2026-09-05", 75, [], [], {"note": "Target"}
    )
    monkeypatch.setattr(
        EstimateHistoryDialog,
        "exec",
        lambda dialog: (
            setattr(dialog, "selected_voucher", "TARGET") or QDialog.DialogCode.Accepted
        ),
    )
    confirmations.always(choice)
    for method in ("information", "warning", "critical"):
        monkeypatch.setattr(
            QMessageBox, method, lambda *args: QMessageBox.StandardButton.Ok
        )
    print_calls = []
    monkeypatch.setattr(
        widget.workflow_controller, "print_estimate", lambda: print_calls.append(True)
    )

    widget.show_history()

    # Asked once, by name: Save, Discard or Cancel.
    assert len(confirmations.shown) == 1
    assert confirmations.shown[0].startswith("Unsaved Estimate")
    if choice == "Cancel" or not valid:
        assert widget.note_edit.text() == "Keep the draft"
        assert widget.voucher_edit.text() == "DRAFT"
        assert widget.item_table.get_all_rows() == before
        assert widget.has_unsaved_changes()
    else:
        assert widget.note_edit.text() == "Target"
        assert widget.voucher_edit.text() == "TARGET"
        assert not widget.has_unsaved_changes()
    saved = history_db.get_estimate_by_voucher("DRAFT")
    assert bool(saved) == (choice == "Save" and valid)
    if saved:
        assert saved["header"]["note"] == "Keep the draft"
        assert len(saved["items"]) == 1
    assert not print_calls


@pytest.mark.parametrize("completion", ["accept", "reject", "close"])
def test_fifty_history_cycles_release_dialogs_and_workers(
    qtbot, history_db, make_estimate_widget, completion
):
    widget = make_estimate_widget(history_db)
    history_db.save_estimate_atomic("1", "2026-09-05", 75, [], [], {})
    seen = []
    timed_out = []
    deadline = 0.0

    def finish_when_loaded():
        dialogs = widget.findChildren(EstimateHistoryDialog)
        if time.monotonic() > deadline:
            timed_out.append(True)
            for dialog in dialogs:
                dialog.reject()
            return
        if not dialogs or not dialogs[-1].estimates_model.rowCount():
            QTimer.singleShot(1, finish_when_loaded)
            return
        dialog = dialogs[-1]
        seen.append(dialog)
        getattr(dialog, completion)()

    try:
        for _ in range(50):
            deadline = time.monotonic() + 5
            QTimer.singleShot(0, finish_when_loaded)
            result = widget.workflow_controller.open_history_dialog()
            assert not timed_out, "History did not load before the cycle deadline"
            assert result == ("1" if completion == "accept" else None)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            assert not widget.findChildren(EstimateHistoryDialog)
            assert not any(
                thread.name == "estimate-history-loader"
                for thread in threading.enumerate()
            )
    finally:
        for dialog in seen:
            if isValid(dialog):
                dialog._load_runner.shutdown()
                dialog.close()
                dialog.deleteLater()


@pytest.mark.parametrize("action", ["open", "print", "delete"])
def test_sort_then_action_uses_the_originally_selected_voucher(
    qtbot, history_db, monkeypatch, action
):
    from silverestimate.ui import estimate_history as history_module

    for voucher in ("1", "2", "10"):
        history_db.save_estimate_atomic(
            voucher, "2026-09-05", 75, [], [], {"note": voucher}
        )
    dialog = EstimateHistoryDialog(history_db)
    monkeypatch.setattr(history_module, "confirm_estimate_deletion", lambda *_: True)
    shown = []
    monkeypatch.setattr(
        history_module.PrintManager,
        "show_preview",
        lambda _self, payload, parent: shown.append((payload.report.left, parent)),
    )
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *args: QMessageBox.StandardButton.Yes
    )
    monkeypatch.setattr(
        QMessageBox, "information", lambda *args: QMessageBox.StandardButton.Ok
    )
    try:
        qtbot.waitUntil(lambda: dialog.estimates_model.rowCount() == 3)
        model = dialog.estimates_model
        row = next(i for i in range(3) if model.row_payload(i).voucher_no == "2")
        dialog.estimates_table.selectRow(row)
        dialog.estimates_table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        dialog.estimates_table.sortByColumn(0, Qt.SortOrder.DescendingOrder)
        assert dialog.get_selected_voucher() == "2"
        if action == "open":
            dialog.accept()
            assert dialog.selected_voucher == "2"
        elif action == "print":
            dialog.print_estimate()
            assert shown == [("Voucher: 2", dialog)]
        else:
            dialog.delete_selected_estimate()
            assert history_db.get_estimate_by_voucher("2") is None
            assert history_db.get_estimate_by_voucher("1")
            assert history_db.get_estimate_by_voucher("10")
    finally:
        dialog.close()
        dialog.deleteLater()


def test_a_long_history_is_listed_and_sorted_in_full(qtbot, history_db):
    history_db.conn.executemany(
        "INSERT INTO estimates"
        "(voucher_no, voucher_no_int, date, silver_rate, total_fine) "
        "VALUES (?, ?, '2026-09-05', 100, ?)",
        [(str(number), number, 1000 - number) for number in range(1, 701)],
    )
    history_db.conn.commit()
    dialog = EstimateHistoryDialog(history_db)
    try:
        qtbot.waitUntil(lambda: dialog.estimates_model.rowCount() == 700)
        assert dialog.results_summary_label.text() == "700 estimates in these dates"
        assert dialog.get_selected_voucher() == "700"

        # Voucher 1 comes last, and sorting by grand total still finds it.
        dialog.estimates_table.sortByColumn(8, Qt.SortOrder.DescendingOrder)
        first = dialog.estimates_model.row_payload(0)
        assert (first.voucher_no, first.grand_total) == ("1", 99900.0)
        assert dialog.get_selected_voucher() == "700"

        # A reload keeps the choice, however far down the list it is.
        dialog.load_estimates()
        assert dialog.estimates_model.rowCount() == 0
        qtbot.waitUntil(lambda: dialog.estimates_model.rowCount() == 700)
        assert dialog.get_selected_voucher() == "700"
        assert dialog.estimates_table.currentIndex().row() == 699
    finally:
        dialog.close()
        dialog.deleteLater()


def test_history_opens_on_the_highest_number_with_other_vouchers_last(
    qtbot, history_db
):
    for voucher in ("2", "A1", "10", "1_000", "02"):
        history_db.save_estimate_atomic(voucher, "2026-09-05", 75, [], [], {})
    dialog = EstimateHistoryDialog(history_db)
    try:
        qtbot.waitUntil(lambda: dialog.estimates_model.rowCount() == 5)
        model = dialog.estimates_model
        shown = [model.row_payload(row).voucher_no for row in range(5)]
        assert shown == ["10", "2", "02", "A1", "1_000"]
        assert dialog.get_selected_voucher() == "10"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_leaving_history_stops_working_out_totals(history_db, monkeypatch):
    from silverestimate.infrastructure.latest_request_runner import (
        RequestCancelledError,
    )
    from silverestimate.ui import estimate_history as history_module

    for voucher in ("1", "2", "3"):
        history_db.save_estimate_atomic(voucher, "2026-09-05", 75, [], [], {})
    cancelled = threading.Event()
    worked_out = []

    def leave_after_one(**values):
        worked_out.append(values)
        cancelled.set()
        return 0.0

    monkeypatch.setattr(history_module, "calculate_grand_total", leave_after_one)
    request = history_module._HistoryLoadRequest(
        history_db.open_read_connection, None, None, ""
    )
    with pytest.raises(RequestCancelledError):
        history_module._load_history(request, cancelled)
    assert len(worked_out) == 1


def test_closing_during_history_query_releases_reader_and_worker(
    qtbot, history_db, monkeypatch
):
    from silverestimate.infrastructure.sqlite_worker import (
        cancellable_sqlite_connection,
    )
    from silverestimate.ui import estimate_history as history_module

    started = threading.Event()
    closed = threading.Event()

    def slow_query(request, cancel_event):
        try:
            with cancellable_sqlite_connection(
                request.connection_factory, cancel_event
            ) as connection:
                started.set()
                connection.execute("""WITH RECURSIVE n(x) AS (
                    VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x < 100000000
                ) SELECT SUM(x) FROM n""").fetchone()
        finally:
            closed.set()

    monkeypatch.setattr(history_module, "_load_history", slow_query)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: messages.append(args))
    for _ in range(50):
        started.clear()
        closed.clear()
        dialog = EstimateHistoryDialog(history_db)
        try:
            assert started.wait(2)
            dialog.reject()
            assert closed.is_set()
            assert not dialog._load_runner._thread.is_alive()
            qtbot.wait(1)
            assert dialog.estimates_model.rowCount() == 0
            with history_db._broker.maintenance(timeout_seconds=0.1):
                pass
        finally:
            dialog.close()
            dialog.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not messages


@pytest.mark.parametrize("failure", ["database", "inventory"])
def test_history_save_failure_keeps_draft_and_rolls_back_header_and_inventory(
    qtbot, history_db, make_estimate_widget, monkeypatch, confirmations, failure
):
    widget = make_estimate_widget(history_db)
    _draft(widget)
    bar = replace(
        widget.item_table.get_all_rows()[0],
        code="BAR",
        line_key="bar",
        category=EstimateLineCategory.SILVER_BAR,
    )
    widget.item_table.replace_all_rows([bar])
    rows_before = widget.item_table.get_all_rows()
    monkeypatch.setattr(
        EstimateHistoryDialog,
        "exec",
        lambda dialog: (
            setattr(dialog, "selected_voucher", "TARGET") or QDialog.DialogCode.Accepted
        ),
    )
    confirmations.always("Save")
    messages = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: messages.append(args[2]))
    if failure == "database":
        history_db.conn.execute("""CREATE TRIGGER fail_save BEFORE INSERT ON estimates
            BEGIN SELECT RAISE(ABORT, 'Injected save failure'); END""")
    else:
        history_db.conn.execute("""CREATE TRIGGER fail_save BEFORE INSERT ON silver_bars
            BEGIN SELECT RAISE(ABORT, 'Injected inventory failure'); END""")
    widget.show_history()
    assert widget.voucher_edit.text() == "DRAFT"
    assert widget.note_edit.text() == "Keep the draft"
    assert widget.has_unsaved_changes()
    assert widget.item_table.get_all_rows() == rows_before
    assert history_db.get_estimate_by_voucher("DRAFT") is None
    assert _bars_for(history_db, "DRAFT") == []
    assert messages


def test_inventory_failure_keeps_normal_save_draft_and_retry_commits_everything(
    qtbot, history_db, make_estimate_widget, monkeypatch
):
    widget = make_estimate_widget(history_db)
    _draft(widget)
    widget.item_table.replace_all_rows(
        [
            replace(
                widget.item_table.get_all_rows()[0],
                code="BAR",
                line_key="bar",
                category=EstimateLineCategory.SILVER_BAR,
            )
        ]
    )
    rows_before = widget.item_table.get_all_rows()
    workflow = widget.workflow_controller
    printed, cleared, errors, successes = [], [], [], []
    monkeypatch.setattr(workflow, "print_estimate", lambda: printed.append(True))
    monkeypatch.setattr(workflow, "clear_form", lambda **kwargs: cleared.append(True))
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: errors.append(args[2]))
    # Success is reported in the status line, not in a message box.
    monkeypatch.setattr(
        widget,
        "_status",
        lambda message, *_: (
            successes.append(message) if "saved successfully" in message else None
        ),
    )
    history_db.conn.execute("""CREATE TRIGGER fail_save BEFORE INSERT ON silver_bars
        BEGIN SELECT RAISE(ABORT, 'Injected inventory failure'); END""")
    assert workflow.save_estimate() is False
    assert errors and not printed and not cleared and not successes
    assert widget.voucher_edit.text() == "DRAFT"
    assert widget.note_edit.text() == "Keep the draft"
    assert widget.item_table.get_all_rows() == rows_before
    assert widget.has_unsaved_changes()
    assert history_db.get_estimate_by_voucher("DRAFT") is None
    history_db.conn.execute("DROP TRIGGER fail_save")
    assert workflow.save_estimate() is True
    assert printed == cleared == [True]
    assert successes
    saved = history_db.get_estimate_by_voucher("DRAFT")
    bars = _bars_for(history_db, "DRAFT")
    assert len(bars) == 1
    assert bars[0]["source_line_key"] == saved["items"][0]["line_key"]
    assert bars[0]["weight"] == saved["items"][0]["net_wt"]


def test_canceling_history_does_not_prompt_to_replace_the_draft(
    qtbot, history_db, make_estimate_widget, monkeypatch, confirmations
):
    widget = make_estimate_widget(history_db)
    _draft(widget)
    monkeypatch.setattr(
        EstimateHistoryDialog, "exec", lambda dialog: QDialog.DialogCode.Rejected
    )
    widget.show_history()
    assert not confirmations.shown
    assert widget.voucher_edit.text() == "DRAFT"
    assert widget.has_unsaved_changes()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not widget.findChildren(EstimateHistoryDialog)
