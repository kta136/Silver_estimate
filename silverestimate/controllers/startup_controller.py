"""Application startup orchestration for authentication and database initialization."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import TYPE_CHECKING, Optional, cast

from PySide6.QtWidgets import QMessageBox, QWidget

from silverestimate.infrastructure.app_constants import DB_PATH
from silverestimate.security import credential_store
from silverestimate.security.credential_store import CredentialStoreError
from silverestimate.services.auth_service import (
    AuthenticationResult,
    perform_data_wipe,
    run_authentication,
)
from silverestimate.ui.maintenance_progress import MaintenanceProgressDialog

if TYPE_CHECKING:
    from silverestimate.persistence.database_manager import DatabaseManager as DbManager

# Lazy-loaded and monkeypatch-friendly alias used by tests.
DatabaseManager = None


def _resolve_database_manager():
    global DatabaseManager
    if DatabaseManager is None:
        from silverestimate.persistence.database_manager import DatabaseManager as _DBM

        DatabaseManager = _DBM
    return DatabaseManager


class StartupStatus(Enum):
    """Possible outcomes when preparing the application."""

    OK = auto()
    CANCELLED = auto()
    WIPED = auto()
    FAILED = auto()


@dataclass
class StartupResult:
    """Structured result returned by :class:`StartupController`."""

    status: StartupStatus
    db: DbManager | None = None
    silent_wipe: bool = False


class StartupController:
    """Coordinate authentication, optional wipes, and database setup."""

    def __init__(
        self,
        *,
        logger: Optional[logging.Logger] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        self._logger = logger or logging.getLogger(__name__)
        self._parent = parent

    def authenticate_and_prepare(self) -> StartupResult:
        """Authenticate the operator and return a initialized database manager."""
        try:
            auth_result = run_authentication(
                self._logger,
                parent=self._parent,
                db_path=DB_PATH,
            )
        except Exception as exc:  # pragma: no cover - defensive UX handling
            self._logger.critical(
                "Authentication failed with error: %s", exc, exc_info=True
            )
            QMessageBox.critical(
                self._parent,
                "Authentication Error",
                f"Failed to authenticate: {exc}\n\nThe application will now exit.",
            )
            return StartupResult(status=StartupStatus.FAILED)

        if isinstance(auth_result, AuthenticationResult) and auth_result.is_wipe:
            silent = auth_result.silent
            if not silent:
                self._logger.warning("Data wipe requested by operator")
            try:
                if perform_data_wipe(
                    db_path=DB_PATH,
                    logger=self._logger,
                    silent=silent,
                    parent=self._parent,
                ):
                    if not silent:
                        self._logger.info("Data wipe completed; exiting application")
                    return StartupResult(status=StartupStatus.WIPED, silent_wipe=silent)
                if not silent:
                    self._logger.critical("Data wipe failed")
            except Exception as exc:  # pragma: no cover - UX fallback
                if not silent:
                    self._logger.critical(
                        "Data wipe raised exception: %s", exc, exc_info=True
                    )
                QMessageBox.critical(
                    self._parent,
                    "Data Wipe Error",
                    f"Failed to wipe data: {exc}\n\nThe application will now exit.",
                )
                return StartupResult(status=StartupStatus.FAILED)
            return StartupResult(status=StartupStatus.FAILED)

        if auth_result is None:
            self._logger.info(
                "Authentication cancelled or failed; exiting startup sequence"
            )
            return StartupResult(status=StartupStatus.CANCELLED)

        if not self._protect_pending_credentials(auth_result):
            return StartupResult(status=StartupStatus.FAILED)

        try:
            device_secret = self._prepare_device_binding()
        except CredentialStoreError as exc:
            self._logger.critical(
                "Machine-bound database secret is unavailable: %s",
                exc,
                exc_info=True,
            )
            QMessageBox.critical(
                self._parent,
                "Device Binding Error",
                f"The database cannot be opened on this PC: {exc}",
            )
            return StartupResult(status=StartupStatus.FAILED)

        first_setup = not Path(DB_PATH).is_file()
        db_manager = self._initialize_database(
            auth_result.password or "",
            device_secret,
        )
        if db_manager is None:
            return StartupResult(status=StartupStatus.FAILED)
        if auth_result.pending_main_hash and auth_result.pending_backup_hash:
            self._finish_pending_credentials(
                auth_result.pending_main_hash,
                auth_result.pending_backup_hash,
                first_setup=first_setup,
            )
        elif auth_result.rollback_pending_credentials:
            self._clear_transitional_credentials()
        return StartupResult(status=StartupStatus.OK, db=db_manager)

    def _finish_pending_credentials(
        self, main_hash: str, backup_hash: str, *, first_setup: bool
    ) -> None:
        """Make checked passwords current. A failure here never touches the data.

        The database already opened with this password, and the pending entries
        stay in place until both current ones are written, so the next sign-in
        can finish the job. The recovery entry goes first: a current main
        password therefore always has its own recovery password beside it.
        """
        try:
            credential_store.set_password_hash(
                "backup", backup_hash, logger=self._logger
            )
            credential_store.set_password_hash("main", main_hash, logger=self._logger)
        except CredentialStoreError as exc:
            self._logger.error(
                "Pending passwords could not be made current: %s", exc, exc_info=True
            )
            QMessageBox.warning(
                self._parent,
                "Passwords Not Saved Yet",
                "Your data is safe and you can keep working.\n\n"
                "Windows could not save the passwords. Next time, sign in with "
                "the password you just used and the app will try again.\n\n"
                f"Details: {exc}",
            )
            return
        self._clear_transitional_credentials()
        if first_setup:
            title, message = "Setup Complete", "Passwords created successfully."
        else:
            title = "Passwords Saved"
            message = "Your new passwords are saved. Use them from now on."
        QMessageBox.information(self._parent, title, message)

    def _clear_transitional_credentials(self) -> None:
        """Drop leftover entries; one that stays is harmless and retried later."""
        for kind in (
            "pending_main",
            "pending_backup",
            "recovery_main",
            "recovery_backup",
        ):
            try:
                credential_store.delete_password_hash(kind, logger=self._logger)
            except CredentialStoreError:
                self._logger.warning("Could not clear temporary credential %s", kind)

    def _protect_pending_credentials(
        self,
        auth_result: AuthenticationResult,
    ) -> bool:
        """Persist recoverable hashes before a first database is created."""
        if not (auth_result.pending_main_hash and auth_result.pending_backup_hash):
            return True
        try:
            credential_store.set_password_hash(
                "pending_main",
                auth_result.pending_main_hash,
                logger=self._logger,
            )
            credential_store.set_password_hash(
                "pending_backup",
                auth_result.pending_backup_hash,
                logger=self._logger,
            )
        except CredentialStoreError as exc:
            QMessageBox.critical(
                self._parent,
                "Setup Error",
                f"Pending credentials could not be protected: {exc}",
            )
            return False
        return True

    def _prepare_device_binding(self) -> bytes:
        """Load the local secret, creating it only when there is no database yet."""
        secret = credential_store.get_device_binding_secret()
        if secret is not None:
            return credential_store.create_device_binding_secret(logger=self._logger)
        if Path(DB_PATH).resolve().is_file():
            raise CredentialStoreError(
                "the required device-binding secret is missing; copied databases "
                "cannot be registered to a different PC"
            )
        return credential_store.create_device_binding_secret(logger=self._logger)

    def _initialize_database(
        self,
        password: str,
        device_secret: bytes,
    ) -> DbManager | None:
        """Prepare encrypted storage off-thread, then attach the UI writer."""
        db_cls = _resolve_database_manager()
        try:
            os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        except OSError as exc:
            self._logger.critical(
                "Failed to prepare database directory: %s", exc, exc_info=True
            )
            QMessageBox.critical(
                self._parent,
                "Database Error",
                f"Unable to prepare database directory: {exc}",
            )
            return None

        try:
            progress = MaintenanceProgressDialog(
                lambda: db_cls.prepare_startup(
                    DB_PATH, password=password, device_secret=device_secret
                ),
                "Opening Database",
                self._parent,
                message=(
                    "Opening and checking your database.\n"
                    "Any required upgrades will finish before the application opens."
                ),
            )
            try:
                db_manager = cast("DbManager", progress.run_operation())
            finally:
                progress.deleteLater()
            db_manager.attach_prepared_connection()
            self._start_background_preload(db_manager)
            self._logger.info("Database connection established")
            return db_manager
        except Exception as exc:
            self._logger.critical(
                "Failed to connect to encrypted database: %s", exc, exc_info=True
            )
            error_details = (
                f"Failed to connect to encrypted database: {exc}\n\n"
                "This could be due to:\n"
                "- Incorrect password\n"
                "- Corrupted database file\n"
                "- Missing permissions\n\n"
                "The application cannot continue without a valid database connection."
            )
            QMessageBox.critical(self._parent, "Database Error", error_details)
            return None

    def _start_background_preload(self, db_manager: DbManager) -> None:
        """Warm caches during startup so MainWindow stays UI-focused."""
        try:
            db_manager.start_preload_item_cache()
        except Exception as exc:
            self._logger.debug("Item cache preload failed during startup: %s", exc)
