"""Check passwords, and wipe the data when that is asked for at sign-in."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from silverestimate.infrastructure.app_constants import DB_PATH, LOG_DIR
from silverestimate.security import credential_store
from silverestimate.security.credential_store import CredentialStoreError

if TYPE_CHECKING:
    from silverestimate.security.password_service import PasswordHashService

_password_service: PasswordHashService | None = None


def _get_password_service() -> PasswordHashService:
    global _password_service
    if _password_service is None:
        from silverestimate.security.password_service import PasswordHashService

        _password_service = PasswordHashService()
    return _password_service


def warm_password_service() -> None:
    """Load the slow password library while the password is being typed."""
    try:
        _get_password_service()
    except Exception:
        logging.getLogger(__name__).debug(
            "Password service warm-up failed",
            exc_info=True,
        )


def hash_password(
    password: str,
    *,
    logger: logging.Logger | None = None,
) -> str | None:
    """Hash a new password without exposing the security implementation to UI code."""
    logger = logger or logging.getLogger(__name__)
    try:
        return _get_password_service().hash_password(password)
    except Exception:
        logger.error("Password hashing failed", exc_info=True)
        return None


def verify_password(
    stored_hash: str,
    provided_password: str,
    *,
    logger: logging.Logger | None = None,
) -> bool:
    """Return whether a password matches; a hash that cannot be checked does not."""
    from silverestimate.security.password_service import (
        MalformedPasswordHashError,
        PasswordHashError,
    )

    logger = logger or logging.getLogger(__name__)
    try:
        return (
            _get_password_service()
            .verify_password(stored_hash, provided_password)
            .verified
        )
    except MalformedPasswordHashError:
        logger.error("Stored password hash is malformed", exc_info=True)
    except PasswordHashError:
        logger.error("Password verification failed", exc_info=True)
    except Exception:
        logger.error("Password verifier is unavailable", exc_info=True)
    return False


def perform_data_wipe(
    db_path: str = DB_PATH,
    logger: Optional[logging.Logger] = None,
    *,
    silent: bool = False,
) -> None:
    """Delete the encrypted database, its copies and the stored passwords.

    A file that cannot be deleted raises, before any password is removed.
    """
    logger = logger or logging.getLogger(__name__)

    def _log(level: str, message: str, *args, **kwargs) -> None:
        if not silent:
            getattr(logger, level)(message, *args, **kwargs)

    _log("warning", "Initiating data wipe for encrypted database: %s", db_path)
    database = Path(db_path).resolve()
    parent_dir = database.parent
    explicit = {
        database,
        Path(f"{database}-wal"),
        Path(f"{database}-shm"),
        Path(f"{database}-journal"),
        database.with_name(f"{database.stem}.kdf.json"),
        database.with_suffix(".rekey.json"),
        database.with_suffix(".restore.json"),
        database.with_suffix(".binding.json"),
        database.with_suffix(".rekey.target"),
        database.with_suffix(".restore.staged"),
        database.with_suffix(".restore.failed"),
        database.with_suffix(".binding.target"),
        database.with_suffix(".pre-rekey.sqlcipher"),
        database.with_suffix(".pre-restore.sqlcipher"),
        database.with_suffix(".pre-binding.sqlcipher"),
    }
    explicit.update(parent_dir.glob("*.sedbbackup"))
    explicit.update(parent_dir.glob(f"{database.name}*"))
    explicit.update(parent_dir.glob(f"{database.stem}.kdf*"))
    explicit.update(parent_dir.glob(f"{database.stem}.*.json"))
    for base in tuple(explicit):
        explicit.update(
            {Path(f"{base}-wal"), Path(f"{base}-shm"), Path(f"{base}-journal")}
        )
    for candidate in explicit:
        resolved = candidate.resolve()
        if resolved.parent == parent_dir and resolved.exists():
            resolved.unlink()
            _log("info", "Removed encrypted database artifact: %s", resolved)

    # Working folders of a backup or restore that was cut short hold copies.
    for leftover in parent_dir.glob(".silverestimate-*"):
        if leftover.is_dir():
            shutil.rmtree(leftover)
            _log("info", "Removed unfinished maintenance folder: %s", leftover)

    for kind in (
        "main",
        "backup",
        "pending_main",
        "pending_backup",
        "recovery_main",
        "recovery_backup",
        "device_binding",
    ):
        try:
            cred_logger = None if silent else logger
            credential_store.delete_password_hash(
                kind,
                logger=cred_logger,
            )
        except CredentialStoreError:
            # Delete best-effort; continue wiping remaining artifacts.
            pass
    if silent:
        _clear_log_artifacts()
    _log(
        "info",
        "Cleared password hashes and current encrypted database artifacts.",
    )


def _clear_log_artifacts() -> None:
    """Remove application log files and directories without emitting logs."""
    get_log_config_fn: Callable[[], dict[str, object]] | None = None
    try:
        from silverestimate.infrastructure.logger import (  # local import to avoid cycles
            get_log_config as _get_log_config,
        )

        get_log_config_fn = _get_log_config
    except Exception:
        get_log_config_fn = None

    configured_dir = LOG_DIR
    if get_log_config_fn is not None:
        try:
            configured = get_log_config_fn().get("log_dir")
            if configured:
                configured_dir = configured
        except Exception:
            configured_dir = LOG_DIR

    log_dir_path = Path(configured_dir).expanduser()
    if not log_dir_path.is_absolute():
        log_dir_path = Path.cwd() / log_dir_path

    if not log_dir_path.exists():
        return

    try:
        logging.shutdown()
    except Exception as exc:
        logging.getLogger(__name__).debug(
            "Logging shutdown failed before log directory cleanup: %s", exc
        )

    try:
        shutil.rmtree(log_dir_path, ignore_errors=False)
    except OSError:
        # Swallow errors silently to avoid leaking wipe events.
        return
