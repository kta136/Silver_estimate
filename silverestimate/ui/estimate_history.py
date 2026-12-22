#!/usr/bin/env python
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from PySide6.QtCore import QDate, QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableView,
    QVBoxLayout,
)

from silverestimate.domain.estimate_totals import calculate_grand_total
from silverestimate.domain.numeric_policy import WEIGHT_PLACES, fixed_decimal
from silverestimate.infrastructure.latest_request_runner import (
    LatestRequestRunner,
    RequestCancelledError,
)
from silverestimate.infrastructure.sqlite_worker import cancellable_sqlite_connection
from silverestimate.persistence.errors import StorageError
from silverestimate.persistence.estimates_repository import fetch_estimate_history
from silverestimate.ui.display_formatting import (
    count_label,
    format_display_date,
    format_rate,
    format_rupees,
)
from silverestimate.ui.estimate_deletion_dialog import confirm_estimate_deletion
from silverestimate.ui.models import EstimateHistoryRow, EstimateHistoryTableModel
from silverestimate.ui.modern_components import (
    BottomStatusStrip,
    RecordInspector,
    install_table_empty_state,
    polish_dense_table,
)
from silverestimate.ui.toolbar_overflow import ToolbarOverflow

from .icons import get_icon
from .message_dialogs import with_details
from .print_manager import PrintManager
from .shared_screen_theme import build_management_screen_stylesheet
from .themed_controls import ThemedDateEdit
from .window_sizing import resize_to_available_screen, set_usable_minimum_size

# Narrower than this, the filter row drops its heading to keep Search in view.
FULL_FILTER_WIDTH = 1180


@dataclass(frozen=True)
class _HistoryLoadRequest:
    connection_factory: Callable[[threading.Event | None], Any]
    date_from: str | None
    date_to: str | None
    voucher_search: str


def _load_history(
    request: _HistoryLoadRequest, cancel_event: threading.Event
) -> list[EstimateHistoryRow]:
    with cancellable_sqlite_connection(
        request.connection_factory, cancel_event
    ) as connection:
        headers = fetch_estimate_history(
            connection.cursor(),
            date_from=request.date_from,
            date_to=request.date_to,
            voucher_search=request.voucher_search,
        )
    rows = []
    for header in headers:
        # Working out the totals of a long history takes longer than reading it.
        if cancel_event.is_set():
            raise RequestCancelledError
        rows.append(_history_row(header))
    return rows


def _history_row(header: dict[str, Any]) -> EstimateHistoryRow:
    silver_rate = float(header["silver_rate"] or 0.0)
    net_fine = float(header["total_fine"] or 0.0)
    net_wage = float(header["total_wage"] or 0.0)
    return EstimateHistoryRow(
        voucher_no=str(header["voucher_no"] or ""),
        date=str(header["date"] or ""),
        note=str(header["note"] or ""),
        silver_rate=silver_rate,
        total_gross=float(header["total_gross"] or 0.0),
        total_net=float(header["total_net"] or 0.0),
        net_fine=net_fine,
        net_wage=net_wage,
        grand_total=calculate_grand_total(
            net_fine=net_fine,
            net_wage=net_wage,
            silver_rate=silver_rate,
            last_balance_silver=float(header["last_balance_silver"] or 0.0),
            last_balance_amount=float(header["last_balance_amount"] or 0.0),
        ),
    )


class EstimateHistoryDialog(QDialog):
    """Dialog for browsing and selecting past estimates."""

    def __init__(self, db_manager, parent=None):
        super().__init__(parent)  # Use standard parent for QDialog
        self.db_manager = db_manager
        self.logger = logging.getLogger(__name__)
        self.selected_voucher = None
        # Vouchers deleted here, for the screen that opened this window.
        self.deleted_vouchers: set[str] = set()
        self._all_dates = True
        self._voucher_to_reselect: str | None = None
        self._closing = False
        self._load_runner = LatestRequestRunner(
            _load_history,
            self,
            name="estimate-history-loader",
        )
        self._load_runner.result.connect(self._handle_load_result)
        self._load_runner.failed.connect(self._handle_load_error)
        self._load_runner.settled.connect(self._loading_done)
        self.init_ui()
        self.load_estimates()

    def init_ui(self):
        """Set up the user interface."""
        self.setWindowTitle("Estimate History")
        # Wide enough for every column, Grand Total included, beside the
        # details panel.
        set_usable_minimum_size(self, width=1000, height=540)
        # Taller and wider when the screen allows it; the margin is small
        # enough that the selected-estimate panel fits at 1280x720 too.
        resize_to_available_screen(
            self,
            preferred_width=1440,
            preferred_height=800,
            margin=48,
        )
        self.setObjectName("EstimateHistoryDialog")
        self.setStyleSheet(
            build_management_screen_stylesheet(
                root_selector="QDialog#EstimateHistoryDialog",
                card_names=[
                    "HistoryHeaderCard",
                    "HistoryFilterCard",
                    "HistoryActionCard",
                    "HistoryDetailsStrip",
                ],
                title_label="HistoryTitleLabel",
                subtitle_label="HistorySubtitleLabel",
                field_label="HistoryFieldLabel",
                primary_button="HistoryPrimaryButton",
                secondary_button="HistorySecondaryButton",
                danger_button="HistoryDangerButton",
                input_selectors=["QLineEdit", "QDateEdit"],
                include_table=True,
                extra_rules="""
                QLabel#HistorySubtitleLabel {

                }
                QLabel#HistorySummaryLabel {
                    color: __FIELD_TEXT__;
                    font-weight: 600;
                    padding: 5px 2px;
                }
                QLabel#HistoryTitleLabel {
                    font-size: 13pt;
                    color: __HEADER_TEXT__;
                }
                QTableView {
                    color: __TEXT_STRONG__;

                    alternate-background-color: __SURFACE_BG__;
                }
                QTableView::item {
                    padding: 1px 6px;
                }
                QDateEdit {
                    min-width: 112px;
                    max-width: 126px;
                }
                QHeaderView::section {
                    background-color: __HEADER_BG__;
                    color: __FIELD_TEXT__;
                    padding: 5px 7px;
                }
                """,
            )
        )

        # Main layout
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        header_card = QFrame(self)
        header_card.setObjectName("HistoryHeaderCard")
        header_layout = QHBoxLayout(header_card)
        header_layout.setContentsMargins(12, 6, 12, 6)
        header_layout.setSpacing(8)

        header_label = QLabel("Estimate History")
        header_label.setObjectName("HistoryTitleLabel")
        header_layout.addWidget(header_label, 0, Qt.AlignmentFlag.AlignLeft)
        subtitle_label = QLabel("Find, open, print, or delete saved estimates.")
        subtitle_label.setObjectName("HistorySubtitleLabel")
        subtitle_label.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        header_layout.addWidget(subtitle_label, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addStretch(1)
        header_card.hide()

        filter_card = QFrame(self)
        filter_card.setObjectName("HistoryFilterCard")
        filter_layout = QHBoxLayout(filter_card)
        filter_layout.setContentsMargins(12, 7, 12, 7)
        filter_layout.setSpacing(6)
        filter_layout.addWidget(header_label)
        # The window title says the same; this goes first when room is short.
        self._filter_title = header_label

        from_label = QLabel("From")
        from_label.setObjectName("HistoryFieldLabel")
        filter_layout.addWidget(from_label)
        self.date_from = ThemedDateEdit()
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("dd/MM/yyyy")
        first_estimate_date = self._resolve_first_estimate_date()
        self.date_from.setDate(first_estimate_date)
        self.date_from.setMinimumWidth(116)
        self.date_from.setMaximumWidth(126)
        filter_layout.addWidget(self.date_from)

        to_label = QLabel("To")
        to_label.setObjectName("HistoryFieldLabel")
        filter_layout.addWidget(to_label)
        self.date_to = ThemedDateEdit()
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("dd/MM/yyyy")
        self.date_to.setDate(QDate.currentDate())
        self.date_to.setMinimumWidth(116)
        self.date_to.setMaximumWidth(126)
        filter_layout.addWidget(self.date_to)
        for date_edit in (self.date_from, self.date_to):
            date_edit.dateChanged.connect(self._limit_to_dates)

        for text, tip, handler in (
            ("Today", "Show today's estimates", self._show_today),
            ("This Month", "Show this month's estimates", self._show_this_month),
        ):
            quick = QPushButton(text)
            quick.setObjectName("HistorySecondaryButton")
            quick.setToolTip(tip)
            quick.clicked.connect(handler)
            filter_layout.addWidget(quick)
        self.clear_filters_button = QPushButton("All Dates")
        self.clear_filters_button.setObjectName("HistorySecondaryButton")
        self.clear_filters_button.setToolTip(
            "Clear the voucher search and show every saved estimate"
        )
        self.clear_filters_button.clicked.connect(self._clear_filters)
        filter_layout.addWidget(self.clear_filters_button)

        voucher_label = QLabel("Voucher")
        voucher_label.setObjectName("HistoryFieldLabel")
        filter_layout.addWidget(voucher_label)
        self.voucher_search = QLineEdit()
        self.voucher_search.setPlaceholderText("Search voucher...")
        self.voucher_search.setClearButtonEnabled(True)
        self.voucher_search.setMinimumWidth(120)
        self.voucher_search.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        filter_layout.addWidget(self.voucher_search, 1)

        self.search_button = QPushButton("Search")
        self.search_button.setObjectName("HistoryPrimaryButton")
        self.search_button.setIcon(get_icon("search", widget=self, color="#ffffff"))
        self.search_button.setMinimumWidth(88)
        self.search_button.clicked.connect(self.load_estimates)
        # Enter in the filter row searches (see keyPressEvent). Without this Qt
        # would make the first button, Today, the one that Enter presses.
        self.search_button.setDefault(True)
        filter_layout.addWidget(self.search_button)

        self.results_summary_label = QLabel("Loading estimates...")
        self.results_summary_label.setObjectName("HistorySummaryLabel")
        self.results_summary_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.results_summary_label.setMinimumWidth(150)

        layout.addWidget(ToolbarOverflow(filter_card))

        # Estimates table
        self.estimates_table = QTableView(self)
        self.estimates_table.setObjectName("HistoryTable")
        self.estimates_model = EstimateHistoryTableModel(self.estimates_table)
        self.estimates_table.setModel(self.estimates_model)
        header = self.estimates_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(False)
        # The note takes the spare width; the rest fit their figures.
        for column, width in (
            (0, 124),
            (1, 98),
            (3, 104),
            (4, 92),
            (5, 88),
            (6, 88),
            (7, 104),
            (8, 132),
        ):
            self.estimates_table.setColumnWidth(column, width)

        # Table properties
        self.estimates_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.estimates_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.estimates_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.estimates_table.setSortingEnabled(True)
        self.estimates_table.setAlternatingRowColors(True)
        self.estimates_table.setShowGrid(False)
        self.estimates_table.setWordWrap(False)
        self.estimates_table.verticalHeader().setVisible(False)
        polish_dense_table(
            self.estimates_table,
            row_height=28,
            header_height=30,
            show_grid=False,
            hide_vertical_header=True,
        )
        self.estimates_table.doubleClicked.connect(lambda *_: self.accept())
        selection_model = self.estimates_table.selectionModel()
        if selection_model is not None:
            selection_model.selectionChanged.connect(
                lambda *_: self._update_selected_details()
            )

        workspace = QHBoxLayout()
        workspace.addWidget(self.estimates_table, 1)
        layout.addLayout(workspace, 1)
        self._empty_state_overlay = install_table_empty_state(
            self.estimates_table,
            "No estimates match this date range or voucher filter.",
        )

        self.selected_details_strip = RecordInspector("Selected Estimate", self)
        self.selected_details_strip.setObjectName("HistoryDetailsStrip")
        workspace.addWidget(self.selected_details_strip)

        # The footer's summary already gives the count; a second status
        # line repeating it stays out of the layout.
        self.bottom_status_strip = BottomStatusStrip(self)
        self.bottom_status_strip.hide()

        actions_card = QFrame(self)
        actions_card.setObjectName("HistoryActionCard")
        button_layout = QHBoxLayout(actions_card)
        button_layout.setContentsMargins(12, 8, 12, 8)
        button_layout.setSpacing(8)

        self.open_button = QPushButton("Open")
        self.open_button.setObjectName("HistoryPrimaryButton")
        self.open_button.setIcon(get_icon("open", widget=self, color="#ffffff"))
        self.open_button.setToolTip("Open the selected estimate")
        self.open_button.clicked.connect(self.accept)
        button_layout.addWidget(self.open_button)

        self.print_button = QPushButton("Print")
        self.print_button.setObjectName("HistorySecondaryButton")
        self.print_button.setIcon(get_icon("print", widget=self))
        self.print_button.setToolTip("Open print preview for the selected estimate")
        self.print_button.clicked.connect(self.print_estimate)
        button_layout.addWidget(self.print_button)

        self.delete_button = QPushButton("Delete")
        self.delete_button.setObjectName("HistoryDangerButton")
        self.delete_button.setToolTip("Permanently delete the selected estimate")
        self.delete_button.setIcon(get_icon("delete", widget=self, color="#dc2626"))
        self.delete_button.clicked.connect(self.delete_selected_estimate)
        button_layout.addWidget(self.delete_button)

        button_layout.addStretch(1)

        self.close_button = QPushButton("Close")
        self.close_button.setObjectName("HistorySecondaryButton")
        self.close_button.setIcon(get_icon("close", widget=self))
        self.close_button.clicked.connect(self.reject)
        button_layout.addWidget(self.close_button)

        button_layout.insertWidget(0, self.results_summary_label)
        for button, label in (
            (self.open_button, "Open Estimate"),
            (self.print_button, "Print Estimate"),
            (self.delete_button, "Delete Estimate"),
        ):
            button.setText(label)
            self.selected_details_strip.action_layout.addWidget(button)
        layout.addWidget(actions_card)

        self._update_results_summary()
        self._update_selected_details()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Below this width the filter row would need sideways scrolling
        # to reach Search; its heading only repeats the window title.
        self._filter_title.setVisible(self.width() >= FULL_FILTER_WIDTH)

    def _limit_to_dates(self, *_args) -> None:
        """Search between the two dates shown from now on."""
        self._all_dates = False

    def _show_dates(self, start: QDate, end: QDate) -> None:
        """Show a range without it counting as a choice of dates."""
        with QSignalBlocker(self.date_from), QSignalBlocker(self.date_to):
            self.date_from.setDate(start)
            self.date_to.setDate(end)

    def _date_limits(self) -> tuple[str | None, str | None]:
        """Return the dates to search between, or no limits for All Dates."""
        if self._all_dates:
            return None, None
        return (
            self.date_from.date().toString("yyyy-MM-dd"),
            self.date_to.date().toString("yyyy-MM-dd"),
        )

    def _show_range(self, start: QDate, end: QDate) -> None:
        self._show_dates(start, end)
        self._limit_to_dates()
        self.load_estimates()

    def _show_today(self) -> None:
        today = QDate.currentDate()
        self._show_range(today, today)

    def _show_this_month(self) -> None:
        today = QDate.currentDate()
        self._show_range(QDate(today.year(), today.month(), 1), today)

    def _clear_filters(self) -> None:
        self.voucher_search.clear()
        self._show_dates(self._resolve_first_estimate_date(), QDate.currentDate())
        self._all_dates = True
        self.load_estimates()

    def _show_latest_date(self, rows: list[EstimateHistoryRow]) -> None:
        """Let the To date cover every estimate shown, also those dated ahead."""
        latest = max(
            (
                QDate.fromString(date, "yyyy-MM-dd")
                for date in {row.date[:10] for row in rows}
            ),
            default=QDate(),
        )
        if latest.isValid() and latest > self.date_to.date():
            self._show_dates(self.date_from.date(), latest)

    def _resolve_first_estimate_date(self):
        """Resolve the earliest estimate date, falling back to today."""
        today = QDate.currentDate()
        try:
            first_date_str = self.db_manager.get_first_estimate_date()
            if not first_date_str:
                return today
            parsed = QDate.fromString(str(first_date_str), "yyyy-MM-dd")
            return parsed if parsed.isValid() else today
        except Exception:
            return today

    def load_estimates(self):
        """Load every estimate that matches the filters, in the background."""
        if self._closing:
            return
        # The rows are cleared now and arrive later, so remember the choice.
        self._voucher_to_reselect = (
            self.get_selected_voucher() or self._voucher_to_reselect
        )
        self.estimates_model.set_rows([])
        self.results_summary_label.setText("Loading estimates...")
        self._loading = True
        self.search_button.setEnabled(False)
        self._sync_action_buttons()
        self._load_runner.submit(
            _HistoryLoadRequest(
                self.db_manager.open_read_connection,
                *self._date_limits(),
                self.voucher_search.text().strip(),
            )
        )

    def _handle_load_result(self, _generation: int, rows: object) -> None:
        if self._closing or _generation != self._load_runner.generation:
            return
        self._populate_table(cast(list[EstimateHistoryRow], rows))

    def _handle_load_error(self, _generation: int, error: object) -> None:
        if self._closing or _generation != self._load_runner.generation:
            return
        QMessageBox.warning(
            self,
            "Estimates Not Loaded",
            with_details("The saved estimates could not be loaded.", error),
        )

    def _populate_table(self, rows: list[EstimateHistoryRow]) -> None:
        if self._all_dates:
            self._show_latest_date(rows)
        table = self.estimates_table
        table.setUpdatesEnabled(False)
        table.blockSignals(True)
        try:
            self.estimates_model.set_rows(rows)
            self._update_results_summary()
            if rows:
                selected_row = next(
                    (
                        row
                        for row in range(self.estimates_model.rowCount())
                        if self.estimates_model.row_payload(row).voucher_no
                        == self._voucher_to_reselect
                    ),
                    0,
                )
                self._voucher_to_reselect = None
                table.selectRow(selected_row)
                table.scrollTo(self.estimates_model.index(selected_row, 0))
            else:
                table.clearSelection()
            self._update_selected_details()
        finally:
            table.blockSignals(False)
            table.setUpdatesEnabled(True)
            table.viewport().update()

    def _loading_done(self, _generation: int) -> None:
        if self._closing or _generation != self._load_runner.generation:
            return
        try:
            self.search_button.setEnabled(True)
            self._loading = False
            self._sync_action_buttons()
        except Exception as exc:
            self.logger.debug("Failed to re-enable history action buttons: %s", exc)

    def _update_results_summary(self) -> None:
        count = self.estimates_model.rowCount()
        # The empty table already says nothing matched.
        text = ""
        if count:
            text = count_label(count, "estimate") + (
                " matching the voucher search"
                if self.voucher_search.text().strip()
                else " in these dates"
            )
        self.results_summary_label.setText(text)
        text_width = self.results_summary_label.fontMetrics().horizontalAdvance(text)
        self.results_summary_label.setMinimumWidth(max(150, text_width + 24))
        self._update_bottom_status()

    def _update_selected_details(self) -> None:
        strip = getattr(self, "selected_details_strip", None)
        if strip is None:
            return
        selection_model = self.estimates_table.selectionModel()
        selected_rows = selection_model.selectedRows() if selection_model else []
        self._sync_action_buttons()
        if not selected_rows:
            strip.setVisible(True)
            strip.set_items([("Voucher No", "-"), ("Date", "-"), ("Grand Total", "-")])
            self._update_bottom_status()
            return
        payload = self.estimates_model.row_payload(selected_rows[0].row())
        if payload is None:
            strip.setVisible(True)
            strip.set_items([("Voucher No", "-"), ("Date", "-"), ("Grand Total", "-")])
            self._update_bottom_status()
            return
        strip.setVisible(True)
        strip.set_items(
            [
                ("Voucher No", payload.voucher_no),
                ("Date", format_display_date(payload.date)),
                ("Note", payload.note or "-"),
                ("Silver rate", format_rate(payload.silver_rate)),
                ("Gross", f"{fixed_decimal(payload.total_gross, WEIGHT_PLACES)} g"),
                ("Net Wt", f"{fixed_decimal(payload.total_net, WEIGHT_PLACES)} g"),
                ("Net Fine", f"{fixed_decimal(payload.net_fine, WEIGHT_PLACES)} g"),
                ("Net Labour", format_rupees(payload.net_wage)),
                ("Grand Total", format_rupees(payload.grand_total)),
            ]
        )
        self._update_bottom_status()

    def _update_bottom_status(self) -> None:
        strip = getattr(self, "bottom_status_strip", None)
        if strip is None:
            return
        selection_model = self.estimates_table.selectionModel()
        selected = len(selection_model.selectedRows()) if selection_model else 0
        strip.set_left_items([f"Rows: {self.estimates_model.rowCount()}"])
        strip.set_right_items([f"{selected} row selected"])

    def _sync_action_buttons(self) -> None:
        """Open, Print and Delete need a selected estimate and no load running."""
        selection_model = self.estimates_table.selectionModel()
        ready = bool(
            not getattr(self, "_loading", False)
            and selection_model is not None
            and selection_model.selectedRows()
        )
        for name in ("open_button", "print_button", "delete_button"):
            button = getattr(self, name, None)
            if button is not None:
                button.setEnabled(ready)

    def _selected_summary(self) -> str:
        """Date, total and note of the selected estimate, for confirmations."""
        selection_model = self.estimates_table.selectionModel()
        selected_rows = selection_model.selectedRows() if selection_model else []
        if not selected_rows:
            return ""
        payload = self.estimates_model.row_payload(selected_rows[0].row())
        if payload is None:
            return ""
        parts = [
            format_display_date(payload.date),
            f"Grand total {format_rupees(payload.grand_total)}",
        ]
        if payload.note:
            parts.append(payload.note)
        return " · ".join(part for part in parts if part)

    def _cancel_active_loads(self) -> None:
        self._load_runner.shutdown()

    def shutdown_workers(self) -> None:
        """Release background work once, regardless of how this dialog finishes."""
        if self._closing:
            return
        self._closing = True
        self._cancel_active_loads()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # A focused button has already taken Enter for itself.
            if event.isAutoRepeat():
                return
            if not self.estimates_table.hasFocus():
                self.load_estimates()
            elif self.open_button.isEnabled():
                self.accept()
        else:
            super().keyPressEvent(event)

    def done(self, result: int) -> None:
        self.shutdown_workers()
        super().done(result)

    def closeEvent(self, event):
        self.shutdown_workers()
        super().closeEvent(event)

    def get_selected_voucher(self):
        """Get the selected voucher number."""
        selection_model = self.estimates_table.selectionModel()
        assert selection_model is not None
        selected_rows = selection_model.selectedRows()
        if not selected_rows:
            return None
        payload = self.estimates_model.row_payload(selected_rows[0].row())
        return payload.voucher_no if payload is not None else None

    def accept(self):
        """Handle dialog acceptance and return the selected voucher."""
        self.selected_voucher = self.get_selected_voucher()
        if not self.selected_voucher:
            QMessageBox.warning(
                self, "No Estimate Selected", "Select an estimate in the list first."
            )
            return

        super().accept()

    def print_estimate(self):
        """Print the selected estimate."""
        voucher_no = self.get_selected_voucher()
        if not voucher_no:
            QMessageBox.warning(
                self, "No Estimate Selected", "Select an estimate in the list first."
            )
            return

        try:
            estimate_data = self.db_manager.get_estimate_by_voucher(voucher_no)
        except StorageError as exc:
            QMessageBox.warning(
                self,
                "Print Error",
                with_details(f"Estimate {voucher_no} could not be loaded.", exc),
            )
            return
        if not estimate_data:
            QMessageBox.warning(
                self, "Print Error", f"Estimate {voucher_no} could not be loaded."
            )
            return

        manager = PrintManager()
        try:
            payload = manager.estimate_payload(estimate_data)
        except ValueError as exc:
            QMessageBox.warning(self, "Print Error", str(exc))
            return
        manager.show_preview(payload, self)

    def delete_selected_estimate(self):
        """Handle deletion of the selected estimate."""
        voucher_no = self.get_selected_voucher()
        if not voucher_no:
            QMessageBox.warning(
                self, "No Estimate Selected", "Select an estimate in the list first."
            )
            return

        if confirm_estimate_deletion(self, voucher_no, self._selected_summary()):
            try:
                self.db_manager.delete_single_estimate(voucher_no)
            except StorageError as exc:
                QMessageBox.warning(
                    self,
                    "Estimate Not Deleted",
                    with_details(f"Estimate {voucher_no} could not be deleted.", exc),
                )
                return
            self.deleted_vouchers.add(voucher_no)
            # The estimate leaving the list is the confirmation.
            self.load_estimates()
