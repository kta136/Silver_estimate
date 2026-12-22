#!/usr/bin/env python
"""Estimate entry widget - refactored to use controller components."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Mapping, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QWidget

from silverestimate.domain.estimate_entry import LoadedEstimate
from silverestimate.domain.estimate_models import TotalsResult
from silverestimate.persistence.draft_repository import DraftRepository
from silverestimate.presenter import EstimateEntryPresenter

from .estimate_draft_recovery import EstimateDraftRecovery
from .estimate_entry_layout_controller import EstimateEntryLayoutController
from .estimate_entry_logic.constants import (
    COL_CODE,
)
from .estimate_entry_table_controller import EstimateEntryTableController
from .estimate_entry_totals_controller import EstimateEntryTotalsController
from .estimate_entry_workflow_controller import EstimateEntryWorkflowController

if TYPE_CHECKING:
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import (
        QDateEdit,
        QDoubleSpinBox,
        QLabel,
        QLineEdit,
        QMenu,
        QPushButton,
        QSplitter,
        QToolButton,
    )

    from .adapters import EstimateTableAdapter
    from .estimate_entry_components import (
        EstimateTableView,
        PrimaryActionsBar,
        SecondaryActionsBar,
        TotalsPanel,
        VoucherToolbar,
    )


class EstimateEntryWidget(QWidget):
    """Widget for silver estimate entry and management."""

    # Controller-managed controls and state; no dynamic attribute fallback.
    _content_splitter: QSplitter
    bar_fine_label: QLabel
    bar_gross_label: QLabel
    bar_net_label: QLabel
    clear_button: QPushButton
    command_history_action: QAction
    command_settings_action: QAction
    command_undo_row_action: QAction
    date_edit: QDateEdit
    delete_estimate_button: QToolButton
    delete_row_button: QPushButton
    estimate_tools_menu: QMenu
    grand_total_label: QLabel
    history_button: QToolButton
    item_table: EstimateTableView
    last_balance_button: QToolButton
    live_rate_meta_label: QLabel
    live_rate_value_label: QLabel
    load_button: QPushButton
    mode_indicator_label: QLabel
    net_fine_label: QLabel
    net_wage_label: QLabel
    note_edit: QLineEdit
    overall_gross_label: QLabel
    overall_poly_label: QLabel
    primary_actions: PrimaryActionsBar
    print_button: QPushButton
    refresh_rate_button: QToolButton
    return_fine_label: QLabel
    return_gross_label: QLabel
    return_net_label: QLabel
    return_toggle_button: QPushButton
    save_button: QPushButton
    secondary_actions: SecondaryActionsBar
    silver_bar_toggle_button: QPushButton
    silver_bars_button: QToolButton
    silver_rate_spin: QDoubleSpinBox
    toolbar: VoucherToolbar
    total_fine_label: QLabel
    total_gross_label: QLabel
    total_net_label: QLabel
    totals_panel: TotalsPanel
    unsaved_badge: QLabel
    voucher_edit: QLineEdit

    @staticmethod
    def _normalize_wage_type(value: object) -> str:
        return "PC" if str(value or "").strip().upper() == "PC" else "WT"

    @property
    def workflow_controller(self) -> EstimateEntryWorkflowController:
        return self._workflow_controller

    @property
    def layout_controller(self) -> EstimateEntryLayoutController:
        return self._layout_controller

    @property
    def table_controller(self) -> EstimateEntryTableController:
        return self._table_controller

    @property
    def totals_controller(self) -> EstimateEntryTotalsController:
        return self._totals_controller

    # Stable application commands.
    def safe_load_estimate(self) -> None:
        self.workflow_controller.safe_load_estimate()

    def open_saved_estimate(self, voucher_no: str) -> bool:
        return self.workflow_controller.open_saved_estimate(voucher_no)

    def show_history(self) -> None:
        self.workflow_controller.show_history()

    def save_estimate(self) -> None:
        self.workflow_controller.save_estimate()

    def print_estimate(self) -> None:
        self.workflow_controller.print_estimate()

    def clear_form(self, confirm: bool = True) -> None:
        self.workflow_controller.clear_form(confirm=confirm)

    def confirm_exit(self) -> bool:
        return self.workflow_controller.confirm_exit()

    def show_silver_bars(self) -> None:
        self.workflow_controller.show_silver_bars()

    def refresh_silver_rate(self) -> None:
        self.workflow_controller.refresh_silver_rate()

    # EstimateEntryView boundary used by the presenter.
    def prompt_item_selection(self, code: str) -> Optional[Mapping[str, object]]:
        return self.workflow_controller.prompt_item_selection(code)

    def open_history_dialog(self) -> Optional[str]:
        return self.workflow_controller.open_history_dialog()

    def apply_loaded_estimate(self, loaded: LoadedEstimate) -> bool:
        return self.workflow_controller.apply_loaded_estimate(loaded)

    sidebar_actions: QWidget
    status_line_label: QLabel
    command_strip: QWidget
    estimate_more_button: QToolButton

    def __init__(self, db_manager, main_window, estimate_source=None):
        super().__init__()

        self.logger = logging.getLogger(__name__)
        self._layout_controller = EstimateEntryLayoutController(self)
        self._table_controller = EstimateEntryTableController(self)
        self._totals_controller = EstimateEntryTotalsController(self)
        self._workflow_controller = EstimateEntryWorkflowController(self)

        self.db_manager = db_manager
        self.main_window = main_window
        # Tests pass a stand-in for the estimate calls; the app uses the database.
        self.presenter: EstimateEntryPresenter | None = EstimateEntryPresenter(
            self, db_manager if estimate_source is None else estimate_source
        )

        draft_repository = getattr(db_manager, "draft_repository", None)
        self.draft_recovery = (
            EstimateDraftRecovery(self, draft_repository)
            if isinstance(draft_repository, DraftRepository)
            else None
        )
        self.initializing = True
        self._loading_estimate = False
        self._load_estimate_connected = False
        self._estimate_loaded = False
        self._active_voucher_no = ""
        self._last_saved_status = "-"
        self._unsaved_changes = False
        self._unsaved_block = 0
        self.processing_cell = False
        self.last_balance_silver = 0.0
        self.last_balance_amount = 0.0

        self._table_adapter: EstimateTableAdapter | None = None
        self._initial_focus_scheduled = False

        self.return_mode = False
        self.silver_bar_mode = False

        self._column_fit_timer = QTimer(self)
        self._column_fit_timer.setSingleShot(True)
        self._column_fit_timer.setInterval(0)
        self._column_fit_timer.timeout.connect(self.layout_controller.fit_columns)

        self.layout_controller._setup_ui()
        self.layout_controller._load_totals_section_order_setting()
        self.layout_controller._setup_table_delegates()

        self._panel_save_timer = QTimer(self)
        self._panel_save_timer.setSingleShot(True)
        self._panel_save_timer.setInterval(350)
        self._panel_save_timer.timeout.connect(
            self.layout_controller._save_panel_width_setting
        )
        self.layout_controller._load_panel_width_setting()
        self.layout_controller._apply_column_layout()

        self.table_controller.clear_all_rows()
        self.table_controller.add_empty_row()

        if self.presenter:
            try:
                self.presenter.generate_voucher(silent=True)
                self.logger.info("Generated new voucher silently.")
                self.secondary_actions.enable_delete_estimate(False)
                self._estimate_loaded = False
            except Exception as exc:
                self.logger.error(
                    "Error generating voucher number silently: %s", exc, exc_info=True
                )

        self.layout_controller.connect_signals(skip_load_estimate=True)
        self.layout_controller._wire_component_signals()

        self._totals_timer = QTimer(self)
        self._totals_timer.setSingleShot(True)
        self._totals_timer.setInterval(100)
        self._totals_timer.timeout.connect(self.totals_controller.calculate_totals)

        self._on_unsaved_state_changed(False)
        self._update_mode_tooltip()

        self.layout_controller._load_table_font_size_setting()
        self.layout_controller._load_breakdown_font_size_setting()
        self.layout_controller._load_final_calc_font_size_setting()

        self.initializing = False
        if self.draft_recovery is not None:
            self.draft_recovery.bind_changes()
        self.reconnect_load_estimate()

    def showEvent(self, event):
        super().showEvent(event)
        self.layout_controller.show_command_strip(True)
        if self.draft_recovery is not None:
            self.draft_recovery.schedule_start()
        if self._initial_focus_scheduled:
            return
        self._initial_focus_scheduled = True
        QTimer.singleShot(0, self.force_focus_to_first_cell)

    def show_status(self, message, timeout=3000, level="info"):
        """Log routine progress; show a problem as a brief toast."""
        self.logger.debug("Status: %s", message)
        if level != "info":
            self._show_toast(message, timeout, level)

    def refresh_status_line(self) -> None:
        self._layout_controller.refresh_status_line()

    def _status(self, message, timeout=3000):
        self.show_status(message, timeout)

    def _notify(self, message, timeout=3000, level="info"):
        """Report an outcome the user should see, as a brief toast.

        Routine progress stays in ``_status``; this is for results that
        would otherwise need a message box, such as a save or a deletion.
        """
        self.logger.debug("Status: %s", message)
        self._show_toast(message, timeout, level)

    def _show_toast(self, message, timeout, level) -> None:
        if self.initializing:
            # The main window clears its toast when it brings this screen up.
            QTimer.singleShot(
                0, self, lambda: self._show_toast(message, timeout, level)
            )
            return
        show_toast = getattr(self.main_window, "show_toast", None)
        if callable(show_toast):
            show_toast(message, timeout=timeout, level=level)

    @property
    def open_voucher_no(self) -> str | None:
        """The saved estimate being edited, whatever the number box says now."""
        return self._active_voucher_no if self._estimate_loaded else None

    def has_unsaved_changes(self) -> bool:
        return bool(self._unsaved_changes)

    def _push_unsaved_block(self) -> None:
        self._unsaved_block = self._unsaved_block + 1

    def _pop_unsaved_block(self) -> None:
        if self._unsaved_block > 0:
            self._unsaved_block -= 1

    def _set_unsaved(self, dirty: bool, *, force: bool = False) -> None:
        if not force and dirty and self._unsaved_block > 0:
            return
        previous = self._unsaved_changes
        if dirty and not previous and not self._estimate_loaded:
            self._active_voucher_no = self.voucher_edit.text().strip()
        self._unsaved_changes = dirty
        recovery = self.draft_recovery
        if recovery is not None:
            if dirty:
                recovery.mark_changed()
            else:
                recovery.discard_current()
        if previous != dirty or force:
            self._on_unsaved_state_changed(dirty)

    def _mark_unsaved(self, *_, **__) -> None:
        self._set_unsaved(True)

    def _on_unsaved_state_changed(self, dirty: bool) -> None:
        self.toolbar.show_unsaved_badge(dirty)
        try:
            self.refresh_status_line()
        except Exception as exc:
            self.logger.debug("Could not refresh estimate status strip: %s", exc)
        if self.main_window and hasattr(self.main_window, "setWindowModified"):
            try:
                self.main_window.setWindowModified(bool(dirty))
            except Exception as exc:
                self.logger.debug("Could not update window modified state: %s", exc)

    def _update_mode_tooltip(self) -> None:
        if self.return_mode:
            mode = "Return Items"
        elif self.silver_bar_mode:
            mode = "Silver Bars"
        else:
            mode = "Regular Items"
        tip = f"Current mode: {mode}\nCtrl+R: Return Items\nCtrl+B: Silver Bars"
        try:
            self.mode_indicator_label.setToolTip(tip)
        except Exception as exc:
            self.logger.debug("Could not update mode tooltip: %s", exc)

    def focus_on_empty_row(self, update_visuals=False):
        self.table_controller._get_table_adapter().focus_on_empty_row(
            update_visuals=update_visuals
        )

    def apply_totals(self, totals: TotalsResult) -> None:
        self.totals_panel.set_totals(totals)

    def set_voucher_number(self, voucher_no: str) -> None:
        self._active_voucher_no = voucher_no
        self.voucher_edit.blockSignals(True)
        self.voucher_edit.setText(voucher_no)
        self.voucher_edit.blockSignals(False)

    def populate_row(self, row_index: int, item_data: Mapping[str, object]) -> None:
        self.table_controller._get_table_adapter().populate_row(row_index, item_data)

    def resizeEvent(self, event):
        self.layout_controller._auto_stretch_item_name()
        super().resizeEvent(event)

    def hideEvent(self, event):
        if self.draft_recovery is not None:
            self.draft_recovery.flush()
        self.layout_controller.show_command_strip(False)
        super().hideEvent(event)

    def closeEvent(self, event):
        if not self.confirm_exit():
            event.ignore()
            return
        self.stop_background_work()
        self.layout_controller._save_panel_width_setting()
        super().closeEvent(event)

    def stop_background_work(self) -> None:
        """Stop callbacks before the containing window closes its database."""
        self.workflow_controller.preview_timer.stop()
        if self.draft_recovery is not None:
            self.draft_recovery.stop()

    def keyPressEvent(self, event):
        key = event.key()
        modifiers = event.modifiers()

        if modifiers & Qt.KeyboardModifier.ControlModifier:
            if key == Qt.Key.Key_R:
                self.workflow_controller.toggle_return_mode()
                event.accept()
                return
            if key == Qt.Key.Key_B:
                self.workflow_controller.toggle_silver_bar_mode()
                event.accept()
                return

        super().keyPressEvent(event)

    def force_focus_to_first_cell(self):
        if (
            self.item_table.rowCount() <= 0
            or not self.table_controller._should_force_code_focus()
        ):
            return
        current_index = self.item_table.currentIndex()
        if current_index.isValid() and (
            current_index.row() != 0 or current_index.column() != COL_CODE
        ):
            return
        self.item_table.setFocus(Qt.FocusReason.OtherFocusReason)
        self.table_controller.open_cell(0, COL_CODE)

    def reconnect_load_estimate(self):
        if self._load_estimate_connected:
            return
        self.voucher_edit.returnPressed.connect(self.safe_load_estimate)
        self._load_estimate_connected = True
