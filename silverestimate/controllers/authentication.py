"""Ask for the password at sign-in, or for both passwords on first use."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget

from silverestimate.infrastructure.app_constants import DB_PATH
from silverestimate.security import credential_store
from silverestimate.security.credential_store import CredentialStoreError
from silverestimate.services.auth_service import (
    hash_password,
    verify_password,
    warm_password_service,
)
from silverestimate.ui.login_dialog import LoginDialog


@dataclass(frozen=True)
class AuthenticationResult:
    """Outcome of the authentication flow."""

    password: Optional[str] = None
    wipe_requested: bool = False
    silent: bool = False
    pending_main_hash: Optional[str] = None
    pending_backup_hash: Optional[str] = None
    rollback_pending_credentials: bool = False

    @property
    def is_wipe(self) -> bool:
        return self.wipe_requested


def _matches(stored_hash: str | None, password: str, logger: logging.Logger) -> bool:
    if not stored_hash:
        return False
    return verify_password(stored_hash, password, logger=logger)


def run_authentication(
    logger: Optional[logging.Logger] = None,
    *,
    parent: Optional[QWidget] = None,
    db_path: str = DB_PATH,
) -> Optional[AuthenticationResult]:
    """Handle authentication flow using the LoginDialog."""
    logger = logger or logging.getLogger(__name__)
    logger.info("Starting authentication process")

    backend_status = credential_store.get_backend_status()
    if not backend_status.available:
        logger.critical(
            "Secure credential storage unavailable: %s (%s)",
            backend_status.backend_name,
            backend_status.reason,
        )
        QMessageBox.critical(
            parent,
            "Authentication Error",
            "Secure credential storage is unavailable.\n\n"
            f"Backend: {backend_status.backend_name}\n"
            f"Details: {backend_status.reason}\n\n"
            "Check that Windows Credential Manager is working, then restart the "
            "application.",
        )
        return None
    try:
        password_hash = credential_store.get_password_hash("main")
        backup_hash = credential_store.get_password_hash("backup")
        pending_main_hash = credential_store.get_password_hash("pending_main")
        pending_backup_hash = credential_store.get_password_hash("pending_backup")
    except CredentialStoreError as exc:
        logger.critical("Secure credential storage unavailable: %s", exc, exc_info=True)
        QMessageBox.critical(
            parent,
            "Authentication Error",
            "Secure credential storage is not available on this system.\n\n"
            f"Details: {exc}\n\n"
            "Check that Windows Credential Manager is working, then restart the "
            "application.",
        )
        return None

    has_current_credentials = bool(password_hash and backup_hash)
    has_pending_credentials = bool(pending_main_hash and pending_backup_hash)
    if (
        not has_current_credentials
        and not has_pending_credentials
        and Path(db_path).is_file()
    ):
        logger.critical(
            "Existing machine-bound database has no local credential registration"
        )
        QMessageBox.critical(
            parent,
            "Device Binding Error",
            "An existing encrypted database was found, but this Windows PC does not "
            "have its required local credentials.\n\n"
            "For security, a copied database cannot be adopted or opened on another "
            "PC, even with the correct password.",
        )
        return None

    if has_current_credentials or has_pending_credentials:
        logger.debug("Found existing password hashes, showing login dialog")
        attempt = 0
        while True:
            attempt += 1
            login_dialog = LoginDialog(is_setup=False, parent=parent)
            QTimer.singleShot(0, warm_password_service)
            result = login_dialog.exec()

            if result != QDialog.DialogCode.Accepted:
                logger.info("Login cancelled by user")
                return None

            if login_dialog.was_reset_requested():
                logger.warning("Data wipe requested via reset button")
                return AuthenticationResult(wipe_requested=True, silent=False)

            entered_password = login_dialog.get_password()
            if _matches(password_hash, entered_password, logger):
                logger.info("Authentication successful on attempt %s", attempt)
                return AuthenticationResult(
                    password=entered_password,
                    rollback_pending_credentials=bool(pending_main_hash),
                )
            if _matches(pending_main_hash, entered_password, logger):
                return AuthenticationResult(
                    password=entered_password,
                    pending_main_hash=pending_main_hash,
                    pending_backup_hash=pending_backup_hash,
                )
            if _matches(backup_hash, entered_password, logger) or _matches(
                pending_backup_hash, entered_password, logger
            ):
                return AuthenticationResult(wipe_requested=True, silent=True)

            logger.warning(
                "Authentication failed: incorrect password (attempt %s)", attempt
            )
            QMessageBox.warning(
                parent,
                "Login Failed",
                "Incorrect password. Please try again or use Wipe All Data.",
            )

    logger.info("Password hashes not found in secure store. Starting first-time setup.")
    setup_dialog = LoginDialog(is_setup=True, parent=parent)
    QTimer.singleShot(0, warm_password_service)
    result = setup_dialog.exec()
    if result == QDialog.DialogCode.Accepted:
        logger.info("First-time setup completed")
        password = setup_dialog.get_password()
        backup_password = setup_dialog.get_backup_password()
        hashed_password = hash_password(password, logger=logger)
        hashed_backup = hash_password(backup_password, logger=logger)
        if not hashed_password or not hashed_backup:
            logger.error("Failed to hash passwords during setup")
            QMessageBox.critical(parent, "Setup Error", "Failed to hash passwords.")
            return None
        return AuthenticationResult(
            password=password,
            pending_main_hash=hashed_password,
            pending_backup_hash=hashed_backup,
        )
    logger.info("Setup cancelled by user")
    return None
