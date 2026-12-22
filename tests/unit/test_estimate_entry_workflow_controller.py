from __future__ import annotations

import logging
import types
from typing import Any

import pytest
from PySide6.QtCore import QDate, QModelIndex, QObject, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QDateEdit,
    QDialog,
    QDoubleSpinBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from silverestimate.domain.estimate_entry import (
    EstimateEntryRowState,
    EstimateEntrySnapshot,
    LoadedEstimate,
    SaveItem,
    SaveOutcome,
)
from silverestimate.persistence.errors import RefusedError, StorageError
from silverestimate.ui import estimate_entry_workflow_controller as workflow_module
from silverestimate.ui.estimate_entry_workflow_controller import (
    EstimateEntryWorkflowController,
)


class _MessageBoxStub:
    class StandardButton:
        Yes = 1
        No = 2
        Cancel = 4
        Save = 8
        Discard = 16

    Yes = StandardButton.Yes
    No = StandardButton.No
    Cancel = StandardButton.Cancel
    Discard = StandardButton.Discard

    question_return = Yes
    warning_calls: list[tuple[Any, ...]] = []
    information_calls: list[tuple[Any, ...]] = []
    critical_calls: list[tuple[Any, ...]] = []
    question_calls: list[tuple[Any, ...]] = []

    @classmethod
    def reset(cls) -> None:
        cls.question_return = cls.Yes
        cls.warning_calls = []
        cls.information_calls = []
        cls.critical_calls = []
        cls.question_calls = []

    @classmethod
    def warning(cls, *args):
        cls.warning_calls.append(args)
        return cls.Yes

    @classmethod
    def information(cls, *args):
        cls.information_calls.append(args)
        return cls.Yes

    @classmethod
    def critical(cls, *args):
        cls.critical_calls.append(args)
        return cls.Yes

    @classmethod
    def question(cls, *args):
        cls.question_calls.append(args)
        return cls.question_return


class _ItemTableStub:
    def __init__(self) -> None:
        self._row_count = 2
        self._current_row = 0
        self.block_calls: list[bool] = []
        self.deleted_rows: list[int] = []
        self.can_commit = True
        self.replaced_rows: list[Any] = []
        self.text_cells: dict[tuple[int, int], str] = {}

    def blockSignals(self, value: bool) -> None:
        self.block_calls.append(value)

    def rowCount(self) -> int:
        return self._row_count

    def currentRow(self) -> int:
        return self._current_row

    def delete_row(self, row: int) -> None:
        self.deleted_rows.append(row)
        self._row_count -= 1

    def currentIndex(self) -> QModelIndex:
        return QModelIndex()

    def commit_active_editor(self) -> bool:
        return self.can_commit

    def replace_all_rows(self, rows) -> None:
        self.replaced_rows = list(rows)
        self._row_count = len(self.replaced_rows)

    def get_all_rows(self):
        return ()

    def get_cell_text(self, row: int, col: int) -> str:
        return self.text_cells.get((row, col), "")


class _AdapterStub:
    def __init__(self) -> None:
        self.focus_calls: list[bool] = []

    def focus_on_empty_row(self, *, update_visuals: bool = False) -> None:
        self.focus_calls.append(update_visuals)


class _ReturnSignalStub:
    def __init__(self) -> None:
        self.connected: list[Any] = []
        self.disconnected: list[Any] = []

    def connect(self, callback) -> None:
        self.connected.append(callback)

    def disconnect(self, callback) -> None:
        self.disconnected.append(callback)


class _VoucherEditStub(QObject):
    returnPressed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._text = ""

    def text(self) -> str:
        return self._text

    def setText(self, value: str) -> None:
        self._text = value

    def clear(self) -> None:
        self._text = ""

    def setFocus(self) -> None:
        self.focused = True


class _Host(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.logger = logging.getLogger("test.workflow")
        self.main_window = types.SimpleNamespace()
        self.db_manager = object()
        self.initializing = False
        self._loading_estimate = False
        self._estimate_loaded = False
        self._unsaved_changes = False
        self._unsaved_block = 0
        self.processing_cell = False
        self.return_mode = False
        self.silver_bar_mode = False
        self.last_balance_silver = 0.0
        self.last_balance_amount = 0.0

        self.voucher_edit = _VoucherEditStub()
        self.date_edit = QDateEdit()
        self.date_edit.setDate(QDate(2026, 3, 20))
        self.silver_rate_spin = QDoubleSpinBox()
        self.silver_rate_spin.setValue(0.0)
        self.note_edit = QLineEdit()
        self.delete_estimate_button = QPushButton()
        self.return_toggle_button = QPushButton()
        self.return_toggle_button.setCheckable(True)
        self.silver_bar_toggle_button = QPushButton()
        self.silver_bar_toggle_button.setCheckable(True)
        self.mode_indicator_label = QLabel()
        self.live_rate_value_label = QLabel()
        self.live_rate_meta_label = QLabel()
        self.grand_total_label = QLabel()
        self.command_undo_row_action = QAction(self)
        self.draft_recovery = None
        self.refresh_rate_button = QPushButton()
        self.refresh_rate_button.setEnabled(True)
        self.item_table = _ItemTableStub()

        self._adapter = _AdapterStub()
        self.status_calls: list[tuple[str, int]] = []
        self.opened_cells: list[tuple[int, int]] = []
        self.mode_tooltip_updates = 0
        self.mark_unsaved_calls = 0
        self.schedule_totals_calls = 0
        self.column_fits: list[bool] = []
        self._column_fit_timer = types.SimpleNamespace(
            start=lambda: self.column_fits.append(True)
        )
        self.clear_rows_calls = 0
        self.add_row_calls = 0
        self.calculate_totals_calls = 0
        self.notifications: list[str] = []
        self.notification_levels: list[str] = []
        self.layout_controller = self
        self.table_controller = self
        self.totals_controller = self

    def _status(self, message: str, timeout: int = 3000) -> None:
        self.status_calls.append((message, timeout))

    def _notify(self, message: str, timeout: int = 3000, level: str = "info") -> None:
        self.status_calls.append((message, timeout))
        self.notifications.append(message)
        self.notification_levels.append(level)

    def take_lookup_failure(self) -> str | None:
        return None

    def refresh_status_line(self) -> None:
        pass

    def has_unsaved_changes(self) -> bool:
        return self._unsaved_changes

    def _push_unsaved_block(self) -> None:
        self._unsaved_block += 1

    def _pop_unsaved_block(self) -> None:
        self._unsaved_block -= 1

    def _set_unsaved(self, dirty: bool, *, force: bool = False) -> None:
        del force
        self._unsaved_changes = dirty

    def open_cell(self, row: int, column: int) -> None:
        self.opened_cells.append((row, column))

    def clear_all_rows(self) -> None:
        self.clear_rows_calls += 1
        self.item_table._row_count = 0

    def add_empty_row(self) -> None:
        self.add_row_calls += 1
        self.item_table._row_count += 1

    def calculate_totals(self) -> None:
        self.calculate_totals_calls += 1

    def _get_table_adapter(self) -> _AdapterStub:
        return self._adapter

    def focus_on_empty_row(self, update_visuals: bool = False) -> None:
        self._adapter.focus_on_empty_row(update_visuals=update_visuals)

    def _update_mode_tooltip(self) -> None:
        self.mode_tooltip_updates += 1

    def _mark_unsaved(self) -> None:
        self.mark_unsaved_calls += 1

    def _schedule_totals_recalc(self) -> None:
        self.schedule_totals_calls += 1

    def grow_columns_to_content(self) -> None:
        pass

    def _normalize_wage_type(self, value: object) -> str:
        return "PC" if str(value or "").strip().upper() == "PC" else "WT"

    @property
    def open_voucher_no(self) -> str | None:
        return self._active_voucher_no if self._estimate_loaded else None

    def set_voucher_number(self, voucher_no: str) -> None:
        self._active_voucher_no = voucher_no
        self.voucher_edit.setText(voucher_no)


@pytest.fixture
def workflow_host(qt_app, monkeypatch):  # noqa: ARG001
    _MessageBoxStub.reset()
    monkeypatch.setattr(workflow_module, "QMessageBox", _MessageBoxStub)
    monkeypatch.setattr(workflow_module, "refresh_widget_style", lambda *_a, **_k: None)
    host = _Host()
    controller = EstimateEntryWorkflowController(host)
    yield host, controller
    host.deleteLater()


def _saved(monkeypatch, loaded):
    """What the database holds under any number: an estimate, None or an error."""

    def load(_database, _voucher_no):
        if isinstance(loaded, Exception):
            raise loaded
        return loaded

    monkeypatch.setattr(workflow_module, "load_saved_estimate", load)


def test_load_estimate_shows_the_saved_estimate(workflow_host, monkeypatch):
    host, controller = workflow_host
    loaded = object()
    host.voucher_edit.setText("V101")
    _saved(monkeypatch, loaded)
    monkeypatch.setattr(
        workflow_module.EstimateEntryWorkflowController,
        "apply_loaded_estimate",
        lambda self, value: value is loaded,
    )

    controller.load_estimate()

    assert host.status_calls == [("Loading estimate V101...", 2000)]
    assert host.notifications == []


def test_load_estimate_not_found_preserves_current_entry(workflow_host, monkeypatch):
    host, controller = workflow_host
    host.set_voucher_number("OPEN")
    host.voucher_edit.setText("MISS1")
    _saved(monkeypatch, None)
    host.delete_estimate_button.setEnabled(True)

    controller.load_estimate()

    assert host._estimate_loaded is False
    assert host.delete_estimate_button.isEnabled() is True
    assert host.opened_cells == []
    assert host.voucher_edit.text() == "OPEN"
    # Shown to the user, not only written to a status line nobody sees.
    assert host.notifications[-1] == "No estimate MISS1. Your current entry was kept."
    assert host.notification_levels[-1] == "warning"


def test_load_estimate_reports_error_status(workflow_host, monkeypatch):
    host, controller = workflow_host
    host.set_voucher_number("OPEN")
    host.voucher_edit.setText("ERR1")
    _saved(monkeypatch, RuntimeError("load boom"))

    controller.load_estimate()

    assert host.voucher_edit.text() == "OPEN"
    assert host.notifications[-1] == "Estimate ERR1 could not be opened: load boom"
    assert host.notification_levels[-1] == "error"


def test_safe_load_estimate_respects_unsaved_cancel(
    workflow_host, monkeypatch, confirmations
):
    host, controller = workflow_host
    host.voucher_edit.setText("V202")
    host._unsaved_changes = True
    confirmations.always("Cancel")
    calls = []
    monkeypatch.setattr(
        workflow_module.EstimateEntryWorkflowController,
        "load_estimate",
        lambda self: calls.append("load"),
    )

    controller.safe_load_estimate()

    assert calls == []
    assert host._loading_estimate is False


def test_safe_load_estimate_ignores_empty_voucher(workflow_host, monkeypatch):
    _host, controller = workflow_host
    calls = []
    monkeypatch.setattr(
        workflow_module.EstimateEntryWorkflowController,
        "load_estimate",
        lambda self: calls.append("load"),
    )

    controller.safe_load_estimate()

    assert calls == []


def test_save_estimate_requires_voucher_number(workflow_host):
    host, controller = workflow_host

    controller.save_estimate()

    assert any(
        args[1] == "Voucher Number Needed" for args in _MessageBoxStub.warning_calls
    )
    # The cursor goes to the field that has to be filled in.
    assert host.voucher_edit.focused is True


def test_save_estimate_handles_exception(workflow_host, monkeypatch):
    host, controller = workflow_host
    host.voucher_edit.setText("S004")
    controller._capture_snapshot = lambda: EstimateEntrySnapshot((), 0.0)
    host.db_manager = types.SimpleNamespace(estimate_exists=lambda voucher_no: False)

    class _ServiceStub:
        def __init__(self, snapshot):
            self.snapshot = snapshot

        def execute_save(self, **kwargs):
            del kwargs
            raise RuntimeError("save blew up")

    monkeypatch.setattr(
        workflow_module, "EstimateEntryPersistenceService", _ServiceStub
    )

    controller.save_estimate()

    # A plain sentence first; the technical reason follows as a detail.
    assert any(
        args[1] == "Estimate Not Saved"
        and args[2] == "The estimate could not be saved.\n\nDetails: save blew up"
        for args in _MessageBoxStub.critical_calls
    )


def test_save_estimate_failure_shows_critical(workflow_host, monkeypatch):
    host, controller = workflow_host
    host.voucher_edit.setText("S002")
    controller._capture_snapshot = lambda: EstimateEntrySnapshot((), 0.0)
    host.db_manager = types.SimpleNamespace(estimate_exists=lambda voucher_no: False)

    class _ServiceStub:
        def __init__(self, snapshot):
            self.snapshot = snapshot

        def execute_save(self, **kwargs):
            del kwargs
            return SaveOutcome(
                success=False, message="No good", error_detail="Database is locked"
            ), object()

    monkeypatch.setattr(
        workflow_module, "EstimateEntryPersistenceService", _ServiceStub
    )

    controller.save_estimate()

    assert ("No good", 5000) in host.status_calls
    assert any(
        args[1] == "Estimate Not Saved" for args in _MessageBoxStub.critical_calls
    )
    assert any(
        "Database is locked" in args[2] for args in _MessageBoxStub.critical_calls
    )


def test_delete_current_estimate_success_clears_form(workflow_host, monkeypatch):
    monkeypatch.setattr(
        "silverestimate.ui.estimate_entry_workflow_controller.confirm_estimate_deletion",
        lambda *_: True,
    )
    host, controller = workflow_host
    host.set_voucher_number("DEL1")
    host._estimate_loaded = True
    deleted = []
    host.db_manager = types.SimpleNamespace(delete_single_estimate=deleted.append)
    host.clear_calls = []
    controller.clear_form = lambda confirm=False: host.clear_calls.append(confirm)

    controller.delete_current_estimate()

    assert deleted == ["DEL1"]
    assert host.clear_calls == [False]
    assert host.status_calls[-1] == ("Estimate DEL1 deleted.", 3000)


def test_delete_current_estimate_failure_shows_warning(workflow_host, monkeypatch):
    monkeypatch.setattr(
        "silverestimate.ui.estimate_entry_workflow_controller.confirm_estimate_deletion",
        lambda *_: True,
    )
    host, controller = workflow_host
    host.set_voucher_number("DEL2")
    host._estimate_loaded = True

    def refuse(_voucher_no):
        raise RefusedError("Estimate has issued silver bars.")

    host.db_manager = types.SimpleNamespace(delete_single_estimate=refuse)

    controller.delete_current_estimate()

    assert any(
        args[1] == "Estimate Not Deleted" for args in _MessageBoxStub.warning_calls
    )
    assert any(
        "issued silver bars" in args[2] for args in _MessageBoxStub.warning_calls
    )


def test_print_estimate_handles_preview_validation_error(workflow_host):
    host, controller = workflow_host
    host.voucher_edit.setText("P001")
    controller._build_current_estimate_preview_data = lambda _voucher: (
        _ for _ in ()
    ).throw(ValueError("No valid items found to save."))

    controller.print_estimate()

    assert any(
        "Add at least one valid item before opening print preview." in args[2]
        for args in _MessageBoxStub.warning_calls
    )


def test_print_estimate_handles_preview_build_exception(workflow_host):
    host, controller = workflow_host
    host.voucher_edit.setText("P002")
    controller._build_current_estimate_preview_data = lambda _voucher: (
        _ for _ in ()
    ).throw(RuntimeError("bad preview"))

    controller.print_estimate()

    assert any(args[1] == "Print Error" for args in _MessageBoxStub.critical_calls)


def test_clear_form_resets_modes_and_focuses_first_row(workflow_host):
    host, controller = workflow_host
    host.voucher_edit.setText("OLD")
    host.note_edit.setText("old note")
    host.silver_rate_spin.setValue(91.0)
    host.last_balance_silver = 5.0
    host.last_balance_amount = 100.0
    host.return_mode = True
    host.silver_bar_mode = True
    host.db_manager = types.SimpleNamespace(generate_voucher_no=lambda: "NEXT")

    controller.clear_form(confirm=False)

    assert host.voucher_edit.text() == "NEXT"
    assert host.note_edit.text() == ""
    assert host.silver_rate_spin.value() == pytest.approx(0.0)
    assert host.last_balance_silver == 0.0
    assert host.last_balance_amount == 0.0
    assert host.clear_rows_calls == 1
    assert host.add_row_calls == 1
    assert host.calculate_totals_calls == 1
    assert host.opened_cells[-1] == (0, workflow_module.COL_CODE)
    assert not host.return_mode and not host.silver_bar_mode
    assert host._unsaved_changes is False


def test_confirm_exit_respects_unsaved_state(workflow_host, confirmations):
    host, controller = workflow_host
    assert controller.confirm_exit() is True
    assert confirmations.shown == []

    host._unsaved_changes = True
    confirmations.always("Cancel")
    assert controller.confirm_exit() is False
    confirmations.always("Discard")
    assert controller.confirm_exit() is True
    assert confirmations.shown[-1].startswith("Unsaved Estimate")


def test_a_failed_number_leaves_the_box_empty_and_says_so(workflow_host):
    host, controller = workflow_host
    host.set_voucher_number("7")

    def fail():
        raise StorageError("database failure")

    host.db_manager = types.SimpleNamespace(generate_voucher_no=fail)

    controller.show_next_voucher_number()

    assert host.voucher_edit.text() == ""
    assert host.notifications == ["database failure"]
    assert host.notification_levels == ["error"]


def test_show_history_opens_the_chosen_estimate(workflow_host, monkeypatch):
    host, controller = workflow_host
    loaded, applied = object(), []
    _saved(monkeypatch, loaded)
    monkeypatch.setattr(
        controller, "apply_loaded_estimate", lambda value: applied.append(value) or True
    )

    controller.open_history_dialog = lambda: None
    controller.show_history()
    assert applied == []

    controller.open_history_dialog = lambda: "H001"
    controller.show_history()
    assert applied == [loaded]
    assert host.notifications == []


@pytest.mark.parametrize(
    "saved,message,level",
    [
        (None, "No estimate H001. Your current entry was kept.", "warning"),
        (object(), "Estimate H001 could not be opened.", "error"),
        (
            StorageError("Line 2 could not be read."),
            "Estimate H001 could not be opened: Line 2 could not be read.",
            "error",
        ),
    ],
)
def test_show_history_says_why_an_estimate_was_not_opened(
    workflow_host, monkeypatch, saved, message, level
):
    host, controller = workflow_host
    _saved(monkeypatch, saved)
    monkeypatch.setattr(controller, "apply_loaded_estimate", lambda _loaded: False)
    controller.open_history_dialog = lambda: "H001"

    controller.show_history()

    assert (host.notifications, host.notification_levels) == ([message], [level])


def test_show_history_reports_a_history_window_that_cannot_open(workflow_host):
    host, controller = workflow_host

    def fail():
        raise RuntimeError("history boom")

    controller.open_history_dialog = fail

    controller.show_history()

    assert host.notifications == ["Estimate History could not be opened: history boom"]
    assert host.notification_levels == ["error"]


def test_toggle_modes_updates_indicator(workflow_host):
    host, controller = workflow_host

    controller.toggle_return_mode()
    assert host.return_mode is True
    assert host.mode_indicator_label.text() == "Mode: Return Items"

    controller.toggle_silver_bar_mode()
    assert host.return_mode is False
    assert host.mode_indicator_label.text() == "Mode: Silver Bars"
    assert host._adapter.focus_calls == [True, True]


def test_delete_current_row_updates_totals_and_focus(workflow_host):
    host, controller = workflow_host
    host.item_table._current_row = 1
    host.item_table._row_count = 3

    controller.delete_current_row()

    assert host.item_table.deleted_rows == [1]
    assert host.calculate_totals_calls == 1
    assert host.mark_unsaved_calls == 1
    assert host.opened_cells[-1] == (1, workflow_module.COL_CODE)


def test_delete_current_row_clears_the_only_row_without_asking(workflow_host):
    host, controller = workflow_host
    only = EstimateEntryRowState(code="RING001", gross=5.0)
    host.item_table._current_row = 0
    host.item_table._row_count = 1
    host.item_table.get_all_rows = lambda: (only,)
    questions_before = len(_MessageBoxStub.question_calls)
    warnings_before = len(_MessageBoxStub.warning_calls)

    controller.delete_current_row()

    # The row is removed and a fresh entry row takes its place; nothing asks.
    assert host.item_table.deleted_rows == [0]
    assert host.add_row_calls == 1
    assert host.item_table.rowCount() == 1
    assert len(_MessageBoxStub.question_calls) == questions_before
    assert len(_MessageBoxStub.warning_calls) == warnings_before
    assert controller._deleted_rows[-1] == (0, only)
    # The undo hint is shown to the user, not only written to the status.
    assert workflow_module.ROW_UNDO_SHORTCUT in host.notifications[-1]


def test_delete_current_row_leaves_an_empty_only_row_alone(workflow_host):
    host, controller = workflow_host
    host.item_table._current_row = 0
    host.item_table._row_count = 1
    host.item_table.get_all_rows = lambda: (EstimateEntryRowState(),)

    controller.delete_current_row()

    assert host.item_table.deleted_rows == []
    assert host.status_calls[-1][0] == "This row is already empty."


def test_open_history_dialog_returns_the_chosen_number(workflow_host, monkeypatch):
    host, controller = workflow_host

    class _HistoryDialog:
        def __init__(self, db_manager, parent=None):
            self.db_manager = db_manager
            self.parent = parent
            self.selected_voucher = "H001"
            self.deleted_vouchers = set()

        def exec(self):
            return workflow_module.QDialog.DialogCode.Accepted

        def shutdown_workers(self):
            pass

        def deleteLater(self):
            pass

    monkeypatch.setitem(
        __import__("sys").modules,
        "silverestimate.ui.estimate_history",
        types.SimpleNamespace(EstimateHistoryDialog=_HistoryDialog),
    )

    assert controller.open_history_dialog() == "H001"


def test_show_silver_bars_opens_the_main_window_screen(workflow_host):
    host, controller = workflow_host
    calls = []
    host.main_window = types.SimpleNamespace(
        show_silver_bars=lambda: calls.append("bars")
    )

    controller.show_silver_bars()

    assert calls == ["bars"]


def test_apply_loaded_estimate_preserves_saved_codes_and_pieces(workflow_host):
    host, controller = workflow_host
    loaded = LoadedEstimate(
        voucher_no="L001",
        date="2026-03-19",
        silver_rate=82.5,
        note="loaded note",
        last_balance_silver=1.5,
        last_balance_amount=120.0,
        items=(
            SaveItem(
                code="pc01",
                row_number=1,
                name="PC Item",
                gross=5.0,
                poly=0.0,
                net_wt=5.0,
                purity=92.5,
                wage_rate=10.0,
                pieces=0,
                wage=50.0,
                fine=4.625,
                is_return=False,
                is_silver_bar=False,
                wage_type="PC",
            ),
            SaveItem(
                code="wt01",
                row_number=2,
                name="WT Item",
                gross=3.0,
                poly=0.0,
                net_wt=3.0,
                purity=80.0,
                wage_rate=5.0,
                pieces=9,
                wage=15.0,
                fine=2.4,
                is_return=True,
                is_silver_bar=False,
                wage_type="WT",
            ),
        ),
    )

    assert controller.apply_loaded_estimate(loaded) is True
    assert host.date_edit.date().toString("yyyy-MM-dd") == "2026-03-19"
    assert host.silver_rate_spin.value() == pytest.approx(82.5)
    assert host.note_edit.text() == "loaded note"
    assert host.delete_estimate_button.isEnabled() is True
    assert host.voucher_edit.text() == "L001"
    assert host.add_row_calls == 1
    assert host.calculate_totals_calls == 1
    assert host.column_fits == [True]
    assert len(host.item_table.replaced_rows) == 2
    assert host.item_table.replaced_rows[0].code == "pc01"
    assert host.item_table.replaced_rows[0].pieces == 0
    assert host.item_table.replaced_rows[1].code == "wt01"
    assert host.item_table.replaced_rows[1].pieces == 9


def test_apply_loaded_estimate_returns_false_on_error(workflow_host):
    host, controller = workflow_host
    host.item_table.replace_all_rows = lambda rows: (_ for _ in ()).throw(
        RuntimeError("replace failed")
    )
    loaded = LoadedEstimate(
        voucher_no="FAILLOAD",
        date="bad-date",
        silver_rate=0.0,
        note="",
        last_balance_silver=0.0,
        last_balance_amount=0.0,
        items=(),
    )

    assert controller.apply_loaded_estimate(loaded) is False


def test_handle_silver_rate_changed_schedules_totals_and_unsaved(workflow_host):
    host, controller = workflow_host

    controller._handle_silver_rate_changed()

    assert host.schedule_totals_calls == 1
    assert host.mark_unsaved_calls == 1


def test_capture_snapshot_copies_widget_state(workflow_host):
    host, controller = workflow_host
    host.item_table.get_all_rows = lambda: (
        EstimateEntryRowState(code="A1", row_index=1),
        EstimateEntryRowState(code="B2", row_index=2),
    )
    host.voucher_edit.setText("VM001")
    host.note_edit.setText("note me")
    host.silver_rate_spin.setValue(95.5)
    host.last_balance_silver = 1.25
    host.last_balance_amount = 70.0
    host.return_mode = True

    snapshot = controller._capture_snapshot()

    assert [row.code for row in snapshot.rows] == ["A1", "B2"]
    assert snapshot.silver_rate == pytest.approx(95.5)
    assert snapshot.last_balance_silver == pytest.approx(1.25)
    assert snapshot.last_balance_amount == pytest.approx(70.0)


def test_build_current_estimate_preview_data_uses_the_entry_on_screen(
    workflow_host, monkeypatch
):
    host, controller = workflow_host
    host.db_manager = types.SimpleNamespace(
        get_items_by_codes=lambda codes: {
            "REG001": {"code": "REG001", "tunch": "91 + loss"}
        }
    )
    host.voucher_edit.setText("PX01")
    host.date_edit.setDate(QDate(2026, 3, 20))
    host.note_edit.setText("preview note")
    controller._capture_snapshot = lambda: EstimateEntrySnapshot((), 0.0)

    class _Preparation:
        row_errors: dict[int, str] = {}
        payload = types.SimpleNamespace(
            silver_rate=90.0,
            note="preview note",
            last_balance_silver=1.0,
            last_balance_amount=50.0,
            items=[
                types.SimpleNamespace(
                    row_number=1,
                    snapshot_version=0,
                    tunch=None,
                    code="REG001",
                    name="Regular",
                    gross=10.0,
                    poly=1.0,
                    net_wt=9.0,
                    purity=92.5,
                    wage_rate=10.0,
                    pieces=0,
                    wage=90.0,
                    fine=8.325,
                    is_return=False,
                    is_silver_bar=False,
                )
            ],
        )

    class _ServiceStub:
        def __init__(self, snapshot):
            self.snapshot = snapshot

        def prepare_save_payload(self, **kwargs):
            del kwargs
            return _Preparation()

    monkeypatch.setattr(
        workflow_module, "EstimateEntryPersistenceService", _ServiceStub
    )

    preview = controller._build_current_estimate_preview_data("PX01")

    assert preview["header"]["voucher_no"] == "PX01"
    assert preview["header"]["note"] == "preview note"
    assert preview["items"][0]["item_code"] == "REG001"
    assert preview["items"][0]["tunch"] == "91 + loss"
    assert preview["items"][0]["is_return"] == 0


def test_last_balance_dialog_updates_totals_and_marks_unsaved(
    workflow_host, monkeypatch
):
    host, controller = workflow_host
    monkeypatch.setattr(QDialog, "exec", lambda self: True)

    controller.show_last_balance_dialog()

    assert host.calculate_totals_calls == 1
    assert host.mark_unsaved_calls == 1


def test_refresh_silver_rate_asks_the_live_rate_controller(workflow_host):
    host, controller = workflow_host
    calls: list[str] = []
    host.main_window = types.SimpleNamespace(
        live_rate_controller=types.SimpleNamespace(
            refresh_now=lambda: calls.append(host.live_rate_meta_label.text())
        )
    )

    controller.refresh_silver_rate()

    assert calls == ["Updating"]
    assert host.live_rate_value_label.text() == "Refreshing…"
    assert host.refresh_rate_button.isEnabled() is True
    assert host.status_calls[0] == ("Refreshing live silver rate...", 2000)


def test_refresh_silver_rate_does_nothing_without_a_live_rate_controller(
    workflow_host,
):
    host, controller = workflow_host

    controller.refresh_silver_rate()

    assert host.live_rate_value_label.text() == ""
    assert host.status_calls == []
