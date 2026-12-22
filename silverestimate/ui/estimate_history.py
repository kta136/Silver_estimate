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
from silverestimate.domain.pagination import EstimateHistoryCursor, Page
from silverestimate.infrastructure.latest_request_runner import (
    LatestRequestRunner,
)
from silverestimate.infrastructure.paged_load_state import PagedLoadState
from silverestimate.infrastructure.sqlite_worker import cancellable_sqlite_connection
from silverestimate.persistence.estimates_repository import fetch_estimate_history_page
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
from .preview_build_worker import PreviewBuildController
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
    cursor: EstimateHistoryCursor | None
    append: bool


def _load_history_page(
    request: _HistoryLoadRequest,
    cancel_event: threading.Event,
) -> tuple[_HistoryLoadRequest, Page[dict[str, Any], EstimateHistoryCursor]]:
    with cancellable_sqlite_connection(
        request.connection_factory, cancel_event
    ) as connection:
        connection.execute("BEGIN")
        page = fetch_estimate_history_page(
            connection.cursor(),
            date_from=request.date_from,
            date_to=request.date_to,
            voucher_search=request.voucher_search,
            page_cursor=request.cursor,
            include_total=not request.append,
            limit=500,
        )
    return request, page


class EstimateHistoryDialog(QDialog):
    """Dialog for browsing and selecting past estimates."""

    # Accept db_manager, an explicit main_window_ref, and the standard parent
    def __init__(self, db_manager, main_window_ref, parent=None):
        super().__init__(parent)  # Use standard parent for QDialog
        self.db_manager = db_manager
        self.logger = logging.getLogger(__name__)
        self.main_window = main_window_ref  # Store the explicit reference to MainWindow
        self.selected_voucher = None
        # Vouchers deleted here, for the screen that opened this window.
        self.deleted_vouchers: set[str] = set()
        self._all_dates = True
        self._voucher_to_reselect: str | None = None
        self._closing = False
        self._history_page_state = PagedLoadState[
            dict[str, Any],
            EstimateHistoryCursor,
        ]()
        self._load_runner = LatestRequestRunner(
            _load_history_page,
            self,
            name="estimate-history-loader",
        )
        self._load_runner.result.connect(self._handle_load_result)
        self._load_runner.failed.connect(self._handle_load_error)
        self._load_runner.settled.connect(self._loading_done)
        self._preview_builder = PreviewBuildController(self)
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
        self.estimates_table.horizontalHeader().setToolTip(
            "Sort loaded rows only. Filters search all records. Up to 20,000 rows are displayed; narrow filters to see more."
        )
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

        self.load_more_button = QPushButton("Load More")
        self.load_more_button.setObjectName("HistorySecondaryButton")
        self.load_more_button.setVisible(False)
        self.load_more_button.clicked.connect(lambda: self.load_estimates(append=True))
        button_layout.addWidget(self.load_more_button)
        self.paging_scope_label = QLabel("")
        self.paging_scope_label.setObjectName("HistorySubtitleLabel")
        button_layout.addWidget(self.paging_scope_label)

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

    def _show_latest_date(self, rows: list[dict[str, Any]]) -> None:
        """Let the To date cover every estimate shown, also those dated ahead."""
        latest = max(
            (
                QDate.fromString(str(row.get("date") or "")[:10], "yyyy-MM-dd")
                for row in rows
            ),
            default=QDate(),
        )
        if latest.isValid() and latest > self.date_to.date():
            self._show_dates(self.date_from.date(), latest)

    def _resolve_first_estimate_date(self):
        """Resolve the earliest estimate date, falling back to today."""
        today = QDate.currentDate()
        getter = getattr(self.db_manager, "get_first_estimate_date", None)
        if not callable(getter):
            return today
        try:
            first_date_str = getter()
            if not first_date_str:
                return today
            parsed = QDate.fromString(str(first_date_str), "yyyy-MM-dd")
            return parsed if parsed.isValid() else today
        except Exception:
            return today

    def load_estimates(self, *, append: bool = False):
        """Load estimates based on search criteria (runs queries in a background thread)."""
        if self._closing:
            return
        if not append:
            # The rows are cleared now and arrive later, so remember the choice.
            self._voucher_to_reselect = (
                self.get_selected_voucher() or self._voucher_to_reselect
            )
            self._history_page_state.reset()
            self.estimates_model.set_rows([])
            self.load_more_button.setVisible(False)
        elif not self._history_page_state.has_more:
            return
        self.results_summary_label.setText("Loading estimates...")
        self._loading = True

        # Start threaded load and return early to keep UI responsive
        try:
            self.search_button.setEnabled(False)
            if hasattr(self, "open_button"):
                self.open_button.setEnabled(False)
            if hasattr(self, "print_button"):
                self.print_button.setEnabled(False)
            if hasattr(self, "delete_button"):
                self.delete_button.setEnabled(False)
            self.load_more_button.setEnabled(False)
        except Exception as exc:
            self.logger.debug("Failed to disable history action buttons: %s", exc)

        connection_factory = getattr(self.db_manager, "open_read_connection", None)
        if not callable(connection_factory):
            try:
                rows = self._load_estimates_sync()
                self._populate_table(rows, append=append)
            except Exception as exc:
                self._handle_load_error(0, exc)
            finally:
                self._loading_done(0)
            return

        request = _HistoryLoadRequest(
            connection_factory,
            *self._date_limits(),
            self.voucher_search.text().strip(),
            self._history_page_state.cursor,
            append,
        )
        self._load_runner.submit(request)

    def _load_estimates_sync(
        self,
    ) -> Page[dict[str, Any], EstimateHistoryCursor]:
        getter = getattr(self.db_manager, "get_estimate_history_page", None)
        date_from, date_to = self._date_limits()
        if callable(getter):
            return cast(
                Page[dict[str, Any], EstimateHistoryCursor],
                getter(
                    date_from=date_from,
                    date_to=date_to,
                    voucher_search=self.voucher_search.text().strip(),
                    cursor=self._history_page_state.cursor,
                    limit=500,
                ),
            )
        raise RuntimeError("Estimate history rows are unavailable.")

    def _handle_load_result(self, _generation: int, value: object) -> None:
        if self._closing or _generation != self._load_runner.generation:
            return
        request, page = cast(
            tuple[
                _HistoryLoadRequest,
                Page[dict[str, Any], EstimateHistoryCursor],
            ],
            value,
        )
        self._populate_table(page, append=request.append)

    def _handle_load_error(self, _generation: int, error: object) -> None:
        if self._closing or _generation != self._load_runner.generation:
            return
        QMessageBox.warning(
            self,
            "Estimates Not Loaded",
            with_details("The saved estimates could not be loaded.", error),
        )

    def _populate_table(
        self,
        page: Page[dict[str, Any], EstimateHistoryCursor],
        *,
        append: bool = False,
    ) -> None:
        self._history_page_state.apply(page, append=append)
        history_rows = self._history_page_state.last_page_rows
        if self._all_dates:
            self._show_latest_date(history_rows)
        table = self.estimates_table
        table.setUpdatesEnabled(False)
        table.blockSignals(True)
        try:
            rows = []
            for history_row in history_rows:
                vno = str(history_row.get("voucher_no", "") or "")
                total_gross = float(history_row.get("total_gross", 0.0) or 0.0)
                total_net = float(history_row.get("total_net", 0.0) or 0.0)
                net_fine = float(history_row.get("total_fine", 0.0) or 0.0)
                net_wage = float(history_row.get("total_wage", 0.0) or 0.0)
                silver_rate = float(history_row.get("silver_rate", 0.0) or 0.0)
                last_balance_amount = float(
                    history_row.get("last_balance_amount", 0.0) or 0.0
                )
                last_balance_silver = float(
                    history_row.get("last_balance_silver", 0.0) or 0.0
                )
                rows.append(
                    EstimateHistoryRow(
                        voucher_no=vno,
                        date=str(history_row.get("date", "") or ""),
                        note=str(history_row.get("note", "") or ""),
                        silver_rate=silver_rate,
                        total_gross=total_gross,
                        total_net=total_net,
                        net_fine=net_fine,
                        net_wage=net_wage,
                        grand_total=calculate_grand_total(
                            net_fine=net_fine,
                            net_wage=net_wage,
                            silver_rate=silver_rate,
                            last_balance_silver=last_balance_silver,
                            last_balance_amount=last_balance_amount,
                        ),
                    )
                )
            if append:
                self.estimates_model.append_rows(rows)
            else:
                self.estimates_model.set_rows(rows)
            self._update_results_summary()
            self.load_more_button.setVisible(self._history_page_state.has_more)
            if not append and rows:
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
            elif not append:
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
            self.load_more_button.setEnabled(True)
        except Exception as exc:
            self.logger.debug("Failed to re-enable history action buttons: %s", exc)

    def _update_results_summary(self, row_count: int | None = None) -> None:
        loaded = (
            self.estimates_model.rowCount() if row_count is None else int(row_count)
        )
        total = self._history_page_state.total
        if loaded <= 0:
            # The empty table already says nothing matched.
            text = ""
        elif total is None:
            text = f"{loaded} estimates loaded"
        elif loaded >= total:
            text = count_label(total, "estimate")
        else:
            text = f"{loaded} of {total} estimates"

        if text:
            text += (
                " matching the voucher search"
                if self.voucher_search.text().strip()
                else " in these dates"
            )
        self.results_summary_label.setText(text)
        text_width = self.results_summary_label.fontMetrics().horizontalAdvance(text)
        self.results_summary_label.setMinimumWidth(max(150, text_width + 24))
        # Sorting only reorders what is on screen, which matters only
        # while part of the result is still unloaded.
        scope = ""
        if self._history_page_state.limit_reached:
            scope = "Display limit reached. Narrow the dates or search."
        elif total is not None and 0 < loaded < total:
            scope = "Sorting covers the rows shown. Load more to include the rest."
        self.paging_scope_label.setText(scope)
        self.paging_scope_label.setVisible(bool(scope))
        self._update_bottom_status(loaded)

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

    def _update_bottom_status(self, row_count: int | None = None) -> None:
        strip = getattr(self, "bottom_status_strip", None)
        if strip is None:
            return
        total = self.estimates_model.rowCount() if row_count is None else int(row_count)
        selection_model = self.estimates_table.selectionModel()
        selected = len(selection_model.selectedRows()) if selection_model else 0
        strip.set_left_items([f"Rows: {total}"])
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
        self._preview_builder.shutdown()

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

        # --- Get the print font from the explicitly stored main window reference ---
        print_font_setting = None
        if self.main_window and hasattr(self.main_window, "print_font"):
            print_font_setting = self.main_window.print_font
        # ---------------------------------------------------------

        estimate_data = self.db_manager.get_estimate_by_voucher(voucher_no)
        if not estimate_data:
            QMessageBox.warning(
                self, "Print Error", f"Estimate {voucher_no} could not be loaded."
            )
            return

        print_manager = PrintManager(self.db_manager, print_font=print_font_setting)
        self._start_print_preview_build(
            print_manager=print_manager,
            build_preview=lambda: print_manager.build_estimate_preview_payload(
                voucher_no,
                estimate_data=estimate_data,
            ),
        )

    def _start_print_preview_build(self, *, print_manager, build_preview) -> None:
        if self._closing:
            return
        self._preview_builder.start(
            build_preview,
            on_ready=lambda payload: print_manager.show_preview(
                payload, parent_widget=self
            ),
            on_error=lambda message: QMessageBox.warning(self, "Print Error", message),
            empty_message="Failed to prepare the selected estimate for preview.",
        )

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
                success = self.db_manager.delete_single_estimate(voucher_no)
                if success:
                    self.deleted_vouchers.add(voucher_no)
                    # The estimate leaving the list is the confirmation.
                    self.load_estimates()
                else:
                    QMessageBox.warning(
                        self,
                        "Estimate Not Deleted",
                        with_details(
                            f"Estimate {voucher_no} could not be deleted. "
                            "It may already have been removed.",
                            getattr(self.db_manager, "last_error", None),
                        ),
                    )
            except Exception as e:
                QMessageBox.critical(
                    self,
                    "Estimate Not Deleted",
                    with_details(f"Estimate {voucher_no} could not be deleted.", e),
                )
