"""Commands of the main window that ask, act on the data and report."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Optional, cast

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from silverestimate.persistence.database_driver import ReadConnectionFactory
from silverestimate.persistence.errors import StorageError
from silverestimate.ui.database_maintenance import run_database_maintenance
from silverestimate.ui.message_dialogs import (
    ask_with_option,
    confirm_by_typing,
    confirm_destructive,
    with_details,
)

if TYPE_CHECKING:
    from silverestimate.persistence.database_manager import DatabaseManager


class _ItemCatalogExportWorker(QObject):
    finished = Signal(int)
    error = Signal(str)

    def __init__(
        self, *, connection_factory: ReadConnectionFactory, file_path: str
    ) -> None:
        super().__init__()
        self.connection_factory = connection_factory
        self.file_path = file_path

    def run(self) -> None:
        from silverestimate.services.item_catalog_transfer import (
            export_item_catalog_rows,
            load_item_catalog_rows_from_connection_factory,
        )

        try:
            rows = load_item_catalog_rows_from_connection_factory(
                self.connection_factory
            )
            count = export_item_catalog_rows(rows, self.file_path)
        except Exception as exc:
            self.error.emit(str(exc))
            return
        self.finished.emit(count)


class MainCommands(QObject):
    """Run the commands of the menus and Settings, and show how each ended.

    A QObject so that signals from worker threads reach its handlers on the UI
    thread; a plain object's handler runs on the sending object's thread.
    """

    def __init__(
        self,
        main_window,
        db_manager: DatabaseManager,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        super().__init__()
        self.main_window = main_window
        self.db = db_manager
        self.logger = logger or logging.getLogger(__name__)
        self._catalog_import_active = False
        self._catalog_export_thread: QThread | None = None
        self._catalog_export_worker: _ItemCatalogExportWorker | None = None

    # --- File commands --------------------------------------------------
    def save_estimate(self) -> None:
        try:
            widget = getattr(self.main_window, "estimate_widget", None)
            if widget:
                widget.save_estimate()
            else:
                QMessageBox.information(
                    self.main_window,
                    "Estimate Entry Unavailable",
                    "Open Estimate Entry to save an estimate.",
                )
        except Exception as exc:
            self.logger.error("Save action failed: %s", exc, exc_info=True)
            QMessageBox.critical(
                self.main_window,
                "Estimate Not Saved",
                with_details("The estimate could not be saved.", exc),
            )

    def print_estimate(self) -> None:
        try:
            widget = getattr(self.main_window, "estimate_widget", None)
            if widget:
                widget.print_estimate()
            else:
                QMessageBox.information(
                    self.main_window,
                    "Estimate Entry Unavailable",
                    "Open Estimate Entry to print an estimate.",
                )
        except Exception as exc:
            self.logger.error("Print action failed: %s", exc, exc_info=True)
            QMessageBox.critical(
                self.main_window,
                "Estimate Not Printed",
                with_details("The print preview could not be opened.", exc),
            )

    # --- Data management ------------------------------------------------
    def delete_all_data(self) -> None:
        if not self._ensure_db():
            return

        if not confirm_destructive(
            self._dialog_parent(),
            title="Delete All Data",
            heading="Delete all data?",
            detail=(
                "Every item, estimate, silver bar and list will be removed. "
                "This cannot be undone.\n\n"
                "Back up the database first if you may need any of it."
            ),
            action_label="Delete All Data",
        ) or not self._typed_delete(
            "Delete All Data",
            "Type DELETE to delete all data",
            "Delete All Data",
        ):
            return

        try:
            try:
                self.db.drop_tables()
            except StorageError as exc:
                QMessageBox.critical(
                    self.main_window,
                    "Data Not Deleted",
                    with_details(
                        "The data could not be deleted. Nothing was changed.", exc
                    ),
                )
                return

            self.db.setup_database()
            self._refresh_views_after_data_reset()
            QMessageBox.information(
                self.main_window,
                "All Data Deleted",
                "All data has been deleted.",
            )
        except Exception as exc:
            self.logger.error("Error deleting all data: %s", exc, exc_info=True)
            QMessageBox.critical(
                self.main_window,
                "Data Not Deleted",
                with_details("The data could not be deleted.", exc),
            )

    def restore_item_catalog(self) -> None:
        """Restore a native Silver Estimate item catalog backup."""
        if self._catalog_import_active:
            QMessageBox.information(
                self.main_window,
                "Catalog Restore Running",
                "A catalog restore is already in progress.",
            )
            return
        if not self._ensure_db():
            return

        from silverestimate.services.item_catalog_transfer import (
            ITEM_CATALOG_FILE_FILTER,
            import_item_catalog,
        )

        file_path, _ = QFileDialog.getOpenFileName(
            self.main_window,
            "Restore Item Catalog Backup",
            "",
            ITEM_CATALOG_FILE_FILTER,
        )
        if not file_path:
            return

        confirmed, replace_existing = ask_with_option(
            self._dialog_parent(),
            title="Restore Item Catalog",
            heading="Restore the item catalog from this backup?",
            detail=(
                "Items in the backup are added, and items with the same code "
                "are updated. Items that are not in the backup are kept.\n\n"
                "Tick the box to remove those as well. Estimate rows that used "
                "a removed item keep their figures but lose the link to the "
                "item."
            ),
            option_label="Also remove items that are not in the backup",
            action_label="Restore Catalog",
        )
        if not confirmed:
            return

        self._catalog_import_active = True
        try:
            summary = run_database_maintenance(
                self.db,
                lambda worker: import_item_catalog(
                    worker, file_path, replace_existing=replace_existing
                ),
                "Restoring Item Catalog",
                self.main_window,
            )
        except Exception as exc:
            self.logger.error("Item catalog restore failed: %s", exc, exc_info=True)
            QMessageBox.critical(
                self.main_window,
                "Restore Failed",
                with_details("The item catalog could not be restored.", exc),
            )
            return
        finally:
            self._catalog_import_active = False

        item_master = getattr(self.main_window, "item_master_widget", None)
        if item_master is not None:
            try:
                item_master.load_items()
            except Exception as exc:
                self.logger.warning(
                    "Could not refresh item master after import: %s", exc
                )

        QMessageBox.information(
            self.main_window,
            "Restore Complete",
            "Item catalog restored.\n\n"
            f"Total records: {summary['total']}\n"
            f"Inserted: {summary['inserted']}\n"
            f"Updated: {summary['updated']}\n"
            f"Deleted: {summary['deleted']}",
        )

    def create_item_catalog_backup(self) -> None:
        """Create a native Silver Estimate item catalog backup."""
        if not self._ensure_db():
            return

        from silverestimate.services.item_catalog_transfer import (
            ITEM_CATALOG_FILE_FILTER,
            ensure_catalog_file_suffix,
        )

        default_filename = "item_catalog_backup.seitems.json"
        file_path, _ = QFileDialog.getSaveFileName(
            self.main_window,
            "Create Item Catalog Backup",
            default_filename,
            ITEM_CATALOG_FILE_FILTER,
        )
        if not file_path:
            return

        connection_factory = getattr(self.db, "open_read_connection", None)
        if not callable(connection_factory):
            QMessageBox.critical(
                self.main_window,
                "Catalog Not Backed Up",
                "The database is not available. Please restart the application.",
            )
            return

        self._start_item_catalog_export_worker(
            connection_factory=cast(ReadConnectionFactory, connection_factory),
            file_path=ensure_catalog_file_suffix(file_path),
        )

    def delete_vouchers_by_range(self) -> None:
        from silverestimate.controllers.voucher_deletion import (
            VoucherDeletionController,
        )
        from silverestimate.ui.voucher_range_deletion_dialog import (
            VoucherRangeDeletionDialog,
        )

        if not self._ensure_db():
            return
        dialog = VoucherRangeDeletionDialog(
            VoucherDeletionController(self.db, self.main_window),
            self._dialog_parent(),
        )
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def delete_all_estimates(self) -> None:
        if not self._ensure_db():
            return

        if not confirm_destructive(
            self._dialog_parent(),
            title="Delete All Estimates",
            heading="Delete every estimate?",
            detail=(
                "All saved estimates will be removed. The item catalog is "
                "kept. This cannot be undone.\n\n"
                "Back up the database first if you may need them."
            ),
            action_label="Delete All Estimates",
        ) or not self._typed_delete(
            "Delete All Estimates",
            "Type DELETE to delete every estimate",
            "Delete All Estimates",
        ):
            return

        try:
            self.db.delete_all_estimates()
        except StorageError as exc:
            QMessageBox.critical(
                self.main_window,
                "Estimates Not Deleted",
                with_details(
                    "The estimates could not be deleted. Nothing was changed.", exc
                ),
            )
            return
        QMessageBox.information(
            self.main_window,
            "All Estimates Deleted",
            "All estimates have been deleted.",
        )
        widget = getattr(self.main_window, "estimate_widget", None)
        if widget:
            try:
                widget.clear_form(confirm=False)
            except Exception as form_exc:
                self.logger.error(
                    "Error clearing estimate form: %s", form_exc, exc_info=True
                )

    def _start_item_catalog_export_worker(
        self,
        *,
        connection_factory: ReadConnectionFactory,
        file_path: str,
    ) -> None:
        if self._catalog_export_thread is not None:
            QMessageBox.information(
                self.main_window,
                "Catalog Backup Running",
                "A catalog backup is already in progress.",
            )
            return

        worker = _ItemCatalogExportWorker(
            connection_factory=connection_factory, file_path=file_path
        )
        thread = QThread(self.main_window)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_item_catalog_export_finished)
        worker.error.connect(self._on_item_catalog_export_failed)
        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._clear_item_catalog_export_worker)
        self._catalog_export_worker = worker
        self._catalog_export_thread = thread
        thread.start()

    def _on_item_catalog_export_finished(self, exported_count: int) -> None:
        QMessageBox.information(
            self.main_window,
            "Catalog Backed Up",
            f"Item catalog backup created with {exported_count} items.",
        )

    def _on_item_catalog_export_failed(self, message: str) -> None:
        QMessageBox.critical(
            self.main_window,
            "Catalog Not Backed Up",
            with_details("The item catalog backup could not be created.", message),
        )

    def _clear_item_catalog_export_worker(self) -> None:
        self._catalog_export_worker = None
        self._catalog_export_thread = None

    # --- Helpers --------------------------------------------------------
    def _dialog_parent(self):
        """The open dialog (Settings) if there is one, else the main window."""
        return QApplication.activeModalWidget() or self.main_window

    def _typed_delete(self, title: str, heading: str, action_label: str) -> bool:
        """Second step for mass deletion: the user types the word DELETE."""
        return confirm_by_typing(
            self._dialog_parent(),
            title=title,
            heading=heading,
            detail="This is the last step. It cannot be undone.",
            action_label=action_label,
        )

    def _ensure_db(self) -> bool:
        if not self.db:
            self.logger.error("Database connection is not available")
            QMessageBox.critical(
                self.main_window,
                "Database Unavailable",
                "The database is not available. Please restart the application.",
            )
            return False
        return True

    def _refresh_views_after_data_reset(self) -> None:
        self._refresh_sales_report()
        item_master = getattr(self.main_window, "item_master_widget", None)
        if item_master is not None:
            try:
                item_master.load_items()
            except Exception as exc:
                self.logger.warning("Could not refresh item master: %s", exc)

        estimate_widget = getattr(self.main_window, "estimate_widget", None)
        if estimate_widget is not None:
            try:
                estimate_widget.clear_form(confirm=False)
            except Exception as exc:
                self.logger.warning("Could not clear estimate form: %s", exc)

    def _refresh_sales_report(self) -> None:
        report = getattr(self.main_window, "sales_report_widget", None)
        if report is not None and report.isVisible():
            report.refresh()
