"""Application bootstrap utilities for SilverEstimate."""

from __future__ import annotations

import logging
import sys
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from PySide6.QtCore import QLockFile, Qt, QTimer, qInstallMessageHandler
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from silverestimate.infrastructure import qt_bootstrap
from silverestimate.infrastructure.app_constants import APP_TITLE, DB_PATH
from silverestimate.infrastructure.logger import (
    backup_days_for,
    cleanup_old_logs,
    get_log_config,
    qt_message_handler,
    setup_logging,
)
from silverestimate.infrastructure.paths import get_asset_path, get_fallback_log_dir
from silverestimate.infrastructure.unhandled_errors import UnhandledErrorReporter
from silverestimate.infrastructure.windows_integration import set_app_user_model_id
from silverestimate.ui.application_theme import apply_light_application_theme

if TYPE_CHECKING:
    from PySide6.QtWidgets import QMainWindow

    from silverestimate.persistence.database_manager import DatabaseManager

    MainWindowFactory = Callable[..., QMainWindow]
else:
    MainWindowFactory = Callable[..., Any]


APP_USER_MODEL_ID = "com.silverestimate.app"
APP_LOG_NAME = "silver_app"


class StartupError(RuntimeError):
    """Raised when the main window cannot complete initialization."""


@dataclass
class ApplicationContext:
    """Aggregate of resources created during application bootstrap."""

    app: Optional[QApplication] = None
    logger: Optional[logging.Logger] = None
    db_manager: Optional["DatabaseManager"] = None
    main_window: Optional["QMainWindow"] = None
    dialog_parent: Optional[QWidget] = None
    instance_lock: Optional[QLockFile] = None
    startup_preload_thread: Optional[threading.Thread] = None
    error_reporter: Optional[UnhandledErrorReporter] = None

    def shutdown(self) -> None:
        """Release resources created during startup."""
        if self.error_reporter is not None:
            self.error_reporter.uninstall()
            self.error_reporter = None
        if self.db_manager is not None:
            try:
                self.db_manager.close()
            except Exception as exc:
                if self.logger:
                    self.logger.debug("Failed to close database on exit: %s", exc)
        if self.instance_lock is not None:
            self.instance_lock.unlock()
            self.instance_lock = None


class ApplicationBuilder:
    """Coordinate logging, Qt bootstrapping, authentication, and window creation."""

    def __init__(
        self,
        *,
        main_window_factory: MainWindowFactory,
        startup_preloader: Callable[[], None],
    ) -> None:
        self._main_window_factory = main_window_factory
        self._startup_preloader = startup_preloader

    def run(self) -> int:
        """Build and execute the application, returning an exit code."""
        context = ApplicationContext()
        try:
            return self._run(context)
        except StartupError as exc:
            logger = context.logger or logging.getLogger(__name__)
            logger.critical("Failed to initialize main window: %s", exc, exc_info=True)
            self._show_message_box(
                "Initialization Error",
                str(exc),
            )
            return 1
        except Exception as exc:
            self._handle_unexpected_exception(context, exc)
            return 1
        finally:
            context.shutdown()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _run(self, context: ApplicationContext) -> int:
        """Internal orchestration for startup."""
        self._configure_logging(context)
        self._configure_qt(context)
        context.error_reporter = UnhandledErrorReporter(
            context.logger or logging.getLogger(__name__)
        )
        context.error_reporter.install()
        if not self._acquire_instance_lock(context):
            return 0
        self._schedule_startup_preload(context)
        db_manager, early_exit = self._authenticate(context)
        if early_exit is not None:
            return early_exit
        context.main_window = self._main_window_factory(
            db_manager=db_manager,
            logger=context.logger,
        )
        return self._enter_event_loop(context)

    def _acquire_instance_lock(self, context: ApplicationContext) -> bool:
        """Hold a QLockFile before authentication or any database mutation."""
        lock_path = Path(DB_PATH).resolve().with_suffix(".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(lock_path))
        lock.setStaleLockTime(30_000)
        if not lock.tryLock(0):
            # Qt removes a lock only when its recorded process is no longer live.
            if lock.removeStaleLockFile() and lock.tryLock(0):
                if context.logger:
                    context.logger.warning(
                        "Removed demonstrably stale lock %s", lock_path
                    )
            else:
                if context.logger:
                    context.logger.warning(
                        "Another Silver Estimate instance owns %s", lock_path
                    )
                self._show_message_box(
                    "Silver Estimate Already Running",
                    "Another Silver Estimate instance is already using this database.",
                )
                return False
        context.instance_lock = lock
        return True

    def _schedule_startup_preload(self, context: ApplicationContext) -> None:
        """Warm safe post-login imports in the background once a dialog event loop runs."""

        def run_preloader() -> None:
            try:
                self._startup_preloader()
            except Exception as exc:
                if context.logger:
                    context.logger.debug(
                        "Post-login runtime preload failed: %s",
                        exc,
                        exc_info=True,
                    )

        def start_preloader() -> None:
            context.startup_preload_thread = threading.Thread(
                target=run_preloader,
                name="silverestimate-startup-preload",
                daemon=True,
            )
            context.startup_preload_thread.start()

        QTimer.singleShot(0, start_preloader)

    def _configure_logging(self, context: ApplicationContext) -> None:
        log_config = get_log_config()
        try:
            logger = self._setup_configured_logging(log_config)
        except OSError as exc:
            primary_log_dir = Path(log_config["log_dir"]).resolve()
            fallback_log_dir = get_fallback_log_dir().resolve()
            if primary_log_dir == fallback_log_dir:
                raise
            log_config = {**log_config, "log_dir": str(fallback_log_dir)}
            logger = self._setup_configured_logging(log_config)
            logger.warning(
                "Primary log directory %s was unavailable (%s); using %s",
                primary_log_dir,
                exc,
                fallback_log_dir,
            )
        context.logger = logger
        logger.info("%s starting", APP_TITLE)
        logger.debug("Logging configuration: %s", log_config)

        if log_config.get("auto_cleanup"):
            # The handlers prune at each midnight rollover; this also clears
            # files they do not own, such as logs from before daily rotation.
            try:
                cleanup_old_logs(log_config["log_dir"], log_config["cleanup_days"])
            except Exception as exc:
                logger.error("Startup log cleanup failed: %s", exc, exc_info=True)

    def _setup_configured_logging(self, log_config: dict[str, Any]) -> logging.Logger:
        return setup_logging(
            app_name=APP_LOG_NAME,
            log_dir=log_config["log_dir"],
            debug_mode=log_config["debug_mode"],
            enable_info=log_config["enable_info"],
            enable_error=log_config["enable_error"],
            enable_debug=log_config["enable_debug"],
            backup_days=backup_days_for(log_config),
        )

    def _configure_qt(self, context: ApplicationContext) -> None:
        qt_bootstrap.configure_qt_before_application()
        qInstallMessageHandler(qt_message_handler)
        if context.logger:
            context.logger.debug("Qt message handler installed")

        if sys.platform == "win32":
            set_app_user_model_id(APP_USER_MODEL_ID)

        existing_app = QApplication.instance()
        app = (
            existing_app
            if isinstance(existing_app, QApplication)
            else QApplication(sys.argv)
        )
        context.app = app
        apply_light_application_theme(app, context.logger)
        # Hidden parent widget for dialogs shown before the main window exists.
        context.dialog_parent = QWidget()
        context.dialog_parent.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)

        try:
            icon_path = get_asset_path("assets", "icons", "silverestimate.ico")
            if icon_path.exists():
                app.setWindowIcon(QIcon(str(icon_path)))
            elif context.logger:
                context.logger.debug("Application icon not found at %s", icon_path)
        except Exception as exc:
            if context.logger:
                context.logger.debug("Failed to set application icon: %s", exc)

    def _authenticate(
        self, context: ApplicationContext
    ) -> tuple[Optional["DatabaseManager"], Optional[int]]:
        from silverestimate.controllers.startup_controller import (
            StartupController,
            StartupStatus,
        )

        result = StartupController(
            logger=context.logger, parent=context.dialog_parent
        ).authenticate_and_prepare()

        if result.status is StartupStatus.CANCELLED:
            if context.logger:
                context.logger.info("Authentication cancelled by user. Exiting.")
            return None, 0

        if result.status is StartupStatus.WIPED:
            if context.logger and not result.silent_wipe:
                context.logger.info("Data wipe completed. Exiting.")
            return None, 0

        if result.status is not StartupStatus.OK or result.db is None:
            if context.logger:
                context.logger.critical(
                    "Startup failed during authentication or database initialization."
                )
            return None, 1

        context.db_manager = result.db
        if context.logger:
            context.logger.info("Authentication successful, initializing main window")
        return result.db, None

    def _enter_event_loop(self, context: ApplicationContext) -> int:
        if not context.app or not context.main_window:
            return 1
        if context.logger:
            context.logger.info("Showing main application window")
        context.main_window.show()
        if context.logger:
            context.logger.debug("Entering Qt main event loop")
        exit_code = context.app.exec()
        if context.logger:
            context.logger.info("Application exiting with code %s", exit_code)
        return exit_code

    def _show_message_box(self, title: str, message: str) -> None:
        try:
            if QApplication.instance() is not None:
                QMessageBox.critical(None, title, message)
                return
        except Exception as exc:
            logging.getLogger(__name__).debug(
                "Failed to display startup error dialog: %s", exc
            )
        if sys.platform == "win32":
            try:
                import ctypes

                windll = getattr(ctypes, "windll", None)
                user32 = getattr(windll, "user32", None)
                if user32 is not None:
                    user32.MessageBoxW(None, message, title, 0x10)
            except Exception as exc:
                logging.getLogger(__name__).debug(
                    "Failed to display native startup error dialog: %s", exc
                )

    def _handle_unexpected_exception(
        self,
        context: ApplicationContext,
        exc: Exception,
    ) -> None:
        logger = context.logger
        if logger:
            logger.critical(
                "Unhandled exception during application startup", exc_info=True
            )
        else:
            print(f"CRITICAL ERROR: {exc}")
            print(traceback.format_exc())

        message = (
            "The application encountered a fatal error and cannot continue.\n\n"
            f"Error: {exc}"
        )
        self._show_message_box("Fatal Error", message)
