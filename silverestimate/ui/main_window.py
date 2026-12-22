"""Main application window shell and runtime bootstrap."""

from __future__ import annotations

import logging
import sys
from typing import TYPE_CHECKING, Any, Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from silverestimate.infrastructure.main_window_runtime import (
    MainWindowRuntime,
    build_main_window_runtime,
)
from silverestimate.ui.message_dialogs import ask

if TYPE_CHECKING:
    from silverestimate.controllers.live_rate_controller import LiveRateController
    from silverestimate.persistence.database_manager import DatabaseManager
    from silverestimate.services.settings_service import SettingsService
    from silverestimate.ui.sales_report import SalesReportWidget
    from silverestimate.ui.silver_bar_management import SilverBarWidget

    MainWindowRuntimeBuilder = Callable[..., MainWindowRuntime]
else:
    MainWindowRuntimeBuilder = Callable[..., Any]


class MainWindow(QMainWindow):
    """Main application window for the SilverEstimate app."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        logger=None,
        *,
        settings_service: Optional["SettingsService"] = None,
        runtime_builder: MainWindowRuntimeBuilder = build_main_window_runtime,
        defer_runtime: bool = False,
    ):
        super().__init__()

        from silverestimate.infrastructure.application import StartupError

        if db_manager is None:
            raise StartupError(
                "Database manager not provided. Cannot start application."
            )

        self.logger = logger or logging.getLogger(__name__)
        self.logger.info("Initializing MainWindow")

        self.db: DatabaseManager = db_manager
        self.settings_service = settings_service
        self._runtime_builder = runtime_builder
        self._defer_runtime = bool(defer_runtime)
        self._runtime_initialized = False
        self._runtime_initialization_scheduled = False
        self._runtime_initialization_failed = False
        self._runtime_services_initialized = False
        self._runtime_services_initialization_scheduled = False
        self._closing = False
        self._taskbar_icon_handle: int | None = None
        self._menu_in_title_bar = False
        self._caption = ""
        self.item_master_widget = None
        self.sales_report_widget: Optional["SalesReportWidget"] = None
        # Exists only while the Silver Bars screen is open.
        self.silver_bar_widget: Optional["SilverBarWidget"] = None
        self.live_rate_controller: Optional["LiveRateController"] = None

        self._configure_window_shell()
        self._apply_initial_window_state()

        if not self._defer_runtime:
            self._initialize_runtime()

    def _initialize_runtime(self) -> None:
        if (
            self._runtime_initialized
            or self._runtime_initialization_failed
            or self._closing
        ):
            return

        try:
            runtime = self._runtime_builder(
                main_window=self,
                db_manager=self.db,
                logger=self.logger,
                settings_service=self.settings_service,
            )
            self._attach_runtime(runtime)
            self._initialize_estimate_widget()
            self._remove_loading_page()
            self._runtime_initialized = True
            if self._defer_runtime:
                self._runtime_services_initialization_scheduled = True
                QTimer.singleShot(100, self._initialize_runtime_services)
            else:
                self._initialize_runtime_services()
        except Exception as exc:
            self._runtime_initialization_failed = True
            self.logger.critical("Failed to initialize widgets: %s", exc, exc_info=True)
            message = f"Failed to initialize application widgets: {exc}"
            if not self._defer_runtime:
                from silverestimate.infrastructure.application import StartupError

                raise StartupError(message) from exc
            self._loading_label.setText(
                "The application workspace could not be initialized."
            )
            QMessageBox.critical(self, "Initialization Error", message)
            app = QApplication.instance()
            if app is not None:
                QTimer.singleShot(0, app.quit)

    def _initialize_runtime_services(self) -> None:
        """Finish nonessential startup work after the entry surface is interactive."""
        if self._runtime_services_initialized or self._closing:
            return

        try:
            self.navigation_controller.initialize()
        except Exception as exc:
            self.logger.warning(
                "Navigation menu initialization failed: %s", exc, exc_info=True
            )
        self._initialize_live_rate()
        self._runtime_services_initialized = True

    def _merge_menus_into_title_bar(self) -> None:
        """Put the menus in the title bar where Windows and Qt allow it."""
        from silverestimate.ui import title_bar

        self._menu_in_title_bar = title_bar.merge_menu_into_title_bar(self)
        if self._menu_in_title_bar:
            self.setMenuBar(title_bar.TitleMenuBar(self))

    def _configure_caption(self) -> None:
        from silverestimate.infrastructure.app_constants import APP_TITLE
        from silverestimate.ui.title_bar import BLANK_TITLE

        self._caption = APP_TITLE
        if not self._menu_in_title_bar:
            self.setWindowTitle(f"{APP_TITLE}[*]")
            return
        # The menus take the place of the title; the taskbar keeps the name.
        self.setWindowTitle(BLANK_TITLE)
        self.setAccessibleName(APP_TITLE)
        self._sync_native_caption()

    def _configure_window_shell(self) -> None:
        from silverestimate.infrastructure.paths import get_asset_path
        from silverestimate.infrastructure.windows_integration import apply_taskbar_icon
        from silverestimate.services.settings_service import SettingsService

        self.settings_service = self.settings_service or SettingsService()

        # Window flags are set before anything below asks for the native window.
        self._merge_menus_into_title_bar()

        try:
            icon_path = get_asset_path("assets", "icons", "silverestimate.ico")
            if icon_path.exists():
                icon = QIcon(str(icon_path))
                self.setWindowIcon(icon)
                if sys.platform == "win32":
                    try:
                        hwnd = int(self.winId())
                    except Exception:
                        hwnd = 0
                    self._taskbar_icon_handle = apply_taskbar_icon(
                        hwnd, icon_path, logger=self.logger
                    )
            else:
                self.logger.debug("Window icon not found at %s", icon_path)
        except Exception as exc:
            self.logger.debug("Failed to apply window icon: %s", exc)

        self._configure_caption()

        default_font = QFont("Arial", 8)
        try:
            self.print_font = self.settings_service.load_print_font(default_font)
        except Exception as exc:
            self.logger.warning("Failed to load print font settings: %s", exc)
            self.print_font = default_font

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self._root_layout = QVBoxLayout(self.central_widget)
        self.stack = QStackedWidget(self.central_widget)
        self._root_layout.addWidget(self.stack)
        self.stack.currentChanged.connect(self._clear_toast)

        self._configure_loading_page()

        # Below this the estimate table needs sideways scrolling and the side
        # panel's buttons are cut off. It still fits a 1366x768 display.
        from silverestimate.ui.window_sizing import set_usable_minimum_size

        set_usable_minimum_size(self, width=1280, height=680)

        self._geometry_restored = False
        try:
            self._geometry_restored = self.settings_service.restore_geometry(self)
        except Exception as exc:
            self.logger.debug("Failed to restore window geometry: %s", exc)
        if not self._geometry_restored:
            self.resize(1280, 800)

    def _configure_loading_page(self) -> None:
        """Create the lightweight, explicit startup state shown before input is ready."""
        self._loading_page: QWidget | None = QWidget(self.stack)
        self._loading_page.setObjectName("StartupShell")
        loading_layout = QVBoxLayout(self._loading_page)
        self._loading_label = QLabel(
            "Loading the estimate workspace…\nInput will be ready shortly.",
            self._loading_page,
        )
        self._loading_label.setObjectName("StartupShellMessage")
        self._loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        loading_layout.addWidget(self._loading_label)
        self._loading_progress = QProgressBar(self._loading_page)
        self._loading_progress.setObjectName("StartupShellProgress")
        self._loading_progress.setRange(0, 0)
        self._loading_progress.setTextVisible(False)
        self._loading_progress.setMaximumWidth(420)
        self._loading_progress.setAccessibleName("Loading estimate workspace")
        loading_layout.addWidget(
            self._loading_progress, alignment=Qt.AlignmentFlag.AlignHCenter
        )
        self.stack.addWidget(self._loading_page)
        self.stack.setCurrentWidget(self._loading_page)

    def _remove_loading_page(self) -> None:
        loading_page = getattr(self, "_loading_page", None)
        if loading_page is None:
            return
        self.stack.removeWidget(loading_page)
        loading_page.deleteLater()
        self._loading_page = None

    def _sync_native_caption(self) -> None:
        """Give the taskbar and Alt+Tab the name the title bar no longer shows."""
        if not self._menu_in_title_bar:
            return
        from silverestimate.ui.title_bar import set_native_caption

        marker = "*" if self.isWindowModified() else ""
        try:
            set_native_caption(self, f"{self._caption}{marker}")
        except Exception as exc:
            self.logger.debug("Failed to set the taskbar caption: %s", exc)

    def setWindowModified(self, modified: bool) -> None:
        """Mark unsaved work in the caption, wherever the caption is shown."""
        if not self._menu_in_title_bar:
            super().setWindowModified(modified)
            return
        # Qt would write its blank title over the taskbar caption, and warn
        # that the title has no [*] placeholder.
        self.setAttribute(Qt.WidgetAttribute.WA_WindowModified, bool(modified))
        self._sync_native_caption()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_native_caption()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if (
            self._defer_runtime
            and not self._runtime_initialized
            and not self._runtime_initialization_scheduled
            and not self._runtime_initialization_failed
            and not self._closing
        ):
            self._runtime_initialization_scheduled = True
            QTimer.singleShot(0, self._initialize_runtime)

    def _attach_runtime(self, runtime: MainWindowRuntime) -> None:
        self.settings_service = runtime.settings_service
        self.commands = runtime.commands
        self.navigation_controller = runtime.navigation_controller
        self.live_rate_controller = runtime.live_rate_controller
        self.estimate_widget = runtime.estimate_widget

    def _initialize_estimate_widget(self) -> None:
        self.logger.info("Attaching EstimateEntryWidget")
        self.logger.info("Deferring ItemMasterWidget creation (lazy-load)")
        self.logger.info("Deferring SilverBar view creation (lazy-load)")

        self.stack.addWidget(self.estimate_widget)
        self.stack.setCurrentWidget(self.estimate_widget)

        self.logger.info("Widgets initialized successfully")

    def _initialize_live_rate(self) -> None:
        controller = self.live_rate_controller
        if controller is None:
            return
        try:
            controller.initialize()
        except Exception as rate_error:
            self.logger.debug(
                "Live rate initialization failed: %s",
                rate_error,
                exc_info=True,
            )

    def _apply_initial_window_state(self) -> None:
        if self._geometry_restored:
            return
        try:
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)
        except Exception as exc:
            self.logger.debug(
                "Failed to apply maximized window state: %s",
                exc,
                exc_info=True,
            )

    def show_toast(
        self, message: str, timeout: int = 3000, level: str = "info"
    ) -> None:
        """Show an outcome briefly over the bottom of the window."""
        toast = getattr(self, "status_toast", None)
        if toast is None:
            from silverestimate.ui.status_toast import StatusToast

            toast = StatusToast(self.central_widget)
            self.status_toast = toast
        try:
            toast.show_message(message, timeout, level)
        except RuntimeError as exc:
            self.logger.debug("Failed to show status toast: %s", exc)

    def _clear_toast(self, *_args) -> None:
        """A message about one screen does not follow the user to the next."""
        toast = getattr(self, "status_toast", None)
        if toast is not None:
            try:
                toast.clear_message()
            except RuntimeError as exc:
                self.logger.debug("Failed to clear status toast: %s", exc)

    def show_status_message(
        self, message: str, timeout: int = 3000, level: str = "info"
    ) -> None:
        """Log routine progress; show a problem as a brief toast."""
        self.logger.info("Status: %s", message)
        if level != "info":
            self.show_toast(message, timeout, level)

    def reconfigure_live_rate_from_settings(self) -> None:
        if self.live_rate_controller is not None:
            self.live_rate_controller.apply_settings()

    def show_estimate(self):
        return self.navigation_controller.show_estimate()

    def show_item_master(self):
        return self.navigation_controller.show_item_master()

    def show_silver_bars(self):
        return self.navigation_controller.show_silver_bars()

    def delete_all_data(self, *args, **kwargs):
        del args, kwargs
        return self.navigation_controller.delete_all_data()

    def delete_all_estimates(self, *args, **kwargs):
        del args, kwargs
        return self.navigation_controller.delete_all_estimates()

    def delete_vouchers_by_range(self, *args, **kwargs):
        return self.navigation_controller.delete_vouchers_by_range()

    def show_silver_bar_history(self):
        return self.navigation_controller.show_silver_bar_history()

    def show_estimate_history(self):
        return self.navigation_controller.show_estimate_history()

    def show_sales_report(self):
        return self.navigation_controller.show_sales_report()

    def show_about(self):
        return self.navigation_controller.show_about()

    def closeEvent(self, event):
        """Handle window close event."""
        if not self._closing and not self._confirm_close():
            event.ignore()
            return

        self._closing = True
        self._stop_background_work()
        self.logger.info("Application closing")
        try:
            settings_service = self.settings_service
            if settings_service is not None:
                settings_service.save_geometry(self)
        except Exception as exc:
            self.logger.debug("Failed to save window geometry: %s", exc)
        controller = self.live_rate_controller
        if controller:
            try:
                controller.shutdown()
            except Exception as exc:
                self.logger.debug("Failed to shut down live-rate controller: %s", exc)
        if hasattr(self, "db") and self.db:
            self.logger.debug("Closing database connection")
            self.db.close()
        if sys.platform == "win32" and self._taskbar_icon_handle:
            from silverestimate.infrastructure.windows_integration import (
                destroy_icon_handle,
            )

            destroy_icon_handle(self._taskbar_icon_handle, logger=self.logger)
            self._taskbar_icon_handle = None
        try:
            app = QApplication.instance()
            if app:
                app.quit()
        except Exception as exc:
            self.logger.debug("Failed to quit QApplication cleanly: %s", exc)
        super().closeEvent(event)

    def _confirm_close(self) -> bool:
        """Let each screen save or drop unfinished work; stay open if one cannot."""
        try:
            catalog = getattr(self, "item_master_widget", None)
            if catalog is not None and not catalog.confirm_discard_edits():
                return False
            estimate = getattr(self, "estimate_widget", None)
            confirm = getattr(estimate, "confirm_exit", None)
            return not callable(confirm) or bool(confirm())
        except Exception:
            self.logger.exception("Could not check for unsaved work")
            return ask(
                self,
                title="Close Silver Estimate?",
                heading="Could not check for unsaved work.",
                detail=(
                    "An estimate or item on screen may have changes that are not "
                    "saved. Closing now loses them."
                ),
                action_label="Close Anyway",
                cancel_label="Go Back",
                destructive=True,
                default_to_cancel=True,
            )

    def close_after_restore(self) -> None:
        """Confirm a finished restore and leave.

        What is on screen belongs to the replaced data, so nothing more is asked
        or saved, and autosave stops before the message can be shown.
        """
        self._closing = True
        self._stop_background_work()
        QMessageBox.information(
            self,
            "Backup Restored",
            "The backup is now in place.\n\nSilver Estimate will close. Open it "
            "again and sign in with your current password.",
        )
        self.close()

    def _stop_background_work(self) -> None:
        stop = getattr(self.estimate_widget, "stop_background_work", None)
        if callable(stop):
            stop()
        for widget, method in (
            (self.sales_report_widget, "shutdown_workers"),
            (self.item_master_widget, "shutdown_workers"),
            # Only open while the user is on that screen; see NavigationController.
            (self.silver_bar_widget, "shutdown"),
        ):
            if widget is not None:
                getattr(widget, method)()

    def show_settings_dialog(self):
        """Show the centralized settings dialog."""
        from silverestimate.ui.settings_dialog import SettingsDialog

        dialog = SettingsDialog(main_window_ref=self, parent=self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def show_catalog_restore_dialog(self):
        return self.commands.restore_item_catalog()

    def show_catalog_backup_dialog(self):
        return self.commands.create_item_catalog_backup()


__all__ = ["MainWindow"]
