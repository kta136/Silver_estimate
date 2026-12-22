"""The one way storage says that something could not be done.

A lookup returns what it found, or None only when there is no such record. A
write returns its useful result. Anything else raises a StorageError, and then
nothing was changed.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from silverestimate.persistence.database_driver import Connection, Cursor

if TYPE_CHECKING:
    from silverestimate.persistence.database_manager import DatabaseManager


class StorageError(RuntimeError):
    """The operation could not be done. The text is fit to show the user."""


class RefusedError(StorageError):
    """A rule, a conflict or a missing record stopped it; retrying will not help."""


@contextmanager
def storage_errors(logger: logging.Logger, failure: str = "") -> Iterator[None]:
    """Report any failure of the block as a StorageError opening with ``failure``.

    The storage rules refuse by raising ValueError.
    """
    try:
        yield
    except RefusedError as exc:
        logger.warning("Refused by storage: %s", exc)
        raise
    except StorageError as exc:
        logger.error("Storage failed: %s", exc, exc_info=True)
        raise
    except Exception as exc:
        message = f"{failure}: {exc}" if failure else str(exc)
        if isinstance(exc, ValueError):
            logger.warning("Refused by storage: %s", message)
            raise RefusedError(message) from exc
        logger.error("Storage failed: %s", message, exc_info=True)
        raise StorageError(message) from exc


def open_connection(database: DatabaseManager) -> tuple[Connection, Cursor]:
    """Return the writer connection and its cursor, or say that it is closed."""
    if database.conn is None or database.cursor is None:
        raise StorageError("The database is not open.")
    return database.conn, database.cursor


@contextmanager
def read_transaction(database: DatabaseManager) -> Iterator[Cursor]:
    """Let every read in the block see the data as it is at one moment."""
    conn, cursor = open_connection(database)
    own_transaction = not conn.in_transaction
    if own_transaction:
        conn.execute("BEGIN")
    try:
        yield cursor
    finally:
        if own_transaction:
            conn.rollback()


@contextmanager
def write_transaction(database: DatabaseManager) -> Iterator[Cursor]:
    """Keep every change made in the block, or none of them when it fails."""
    conn, cursor = open_connection(database)
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield cursor
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


__all__ = [
    "RefusedError",
    "StorageError",
    "open_connection",
    "read_transaction",
    "storage_errors",
    "write_transaction",
]
