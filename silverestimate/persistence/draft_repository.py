"""One unfinished entry, kept inside the authenticated SQLCipher database."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable

from silverestimate.persistence.database_driver import Connection, Cursor
from silverestimate.persistence.errors import StorageError

MAX_DRAFT_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class DraftRecord:
    token: str
    voucher_no: str
    payload: str
    updated_utc: str


def saved_estimate_mark(conn: Connection | Cursor, voucher_no: str) -> str | None:
    header = conn.execute(
        "SELECT * FROM estimates WHERE voucher_no=?", (voucher_no,)
    ).fetchone()
    if header is None:
        return None
    digest = hashlib.sha256(repr(tuple(header)).encode("utf-8"))
    for line in conn.execute(
        "SELECT * FROM estimate_items WHERE voucher_no=? ORDER BY id", (voucher_no,)
    ).fetchall():
        digest.update(repr(tuple(line)).encode("utf-8"))
    return digest.hexdigest()


class DraftRepository:
    """Owner-thread writes with a short busy timeout.

    The entry being typed owns the single slot in ``estimate_draft``. Any other
    copy found there moves to ``kept_drafts`` to be decided about later, so an old
    copy is never lost and never stops the current entry from being kept.
    """

    def __init__(
        self,
        connection: Callable[[], Connection | None],
        maintenance: Callable[[], bool],
    ):
        self._connection = connection
        self._maintenance = maintenance

    def load(self, *, exclude: str | None = None) -> DraftRecord | None:
        """Return the copy to offer: the last entry's, else the newest kept one."""
        conn = self._connection()
        if conn is None or self._maintenance():
            raise StorageError("Draft recovery storage is unavailable")
        row = conn.execute(
            "SELECT token,voucher_no,payload,updated_utc FROM ("
            "SELECT 0 AS kept,token,voucher_no,payload,updated_utc FROM estimate_draft "
            "UNION ALL "
            "SELECT 1,token,voucher_no,payload,updated_utc FROM kept_drafts) "
            "WHERE token IS NOT ? ORDER BY kept,updated_utc DESC LIMIT 1",
            (exclude,),
        ).fetchone()
        return DraftRecord(*row) if row else None

    def saved_mark(self, voucher_no: str) -> str | None:
        """Fingerprint a saved estimate; None when there is none by that number.

        A recovery copy carries the mark of the estimate it was changing. A number
        alone cannot tell whether that estimate was since saved again, moved to
        another number, or deleted and its number given to a different one.
        """
        conn = self._connection()
        if conn is None or self._maintenance():
            raise StorageError("Draft recovery storage is unavailable")
        return saved_estimate_mark(conn, voucher_no)

    def write(
        self, token: str, voucher_no: str, payload: str, *, expected_token: str | None
    ) -> bool:
        if len(payload.encode("utf-8")) > MAX_DRAFT_BYTES:
            raise ValueError("Draft exceeds the 8 MiB recovery limit")
        updated = datetime.now(UTC).isoformat(timespec="seconds")

        def change(conn: Connection, owner: str | None) -> bool:
            if owner is not None and owner != expected_token:
                self._transfer(conn, "estimate_draft", "kept_drafts", owner)
            conn.execute(
                "INSERT INTO estimate_draft(slot,token,voucher_no,payload,updated_utc) VALUES(1,?,?,?,?) "
                "ON CONFLICT(slot) DO UPDATE SET token=excluded.token,voucher_no=excluded.voucher_no,"
                "payload=excluded.payload,updated_utc=excluded.updated_utc",
                (token, voucher_no, payload, updated),
            )
            return True

        return self._change(change)

    def delete(self, token: str) -> bool:
        def change(conn: Connection, owner: str | None) -> bool:
            conn.execute("DELETE FROM kept_drafts WHERE token=?", (token,))
            if conn.execute("SELECT changes()").fetchone()[0]:
                return True
            if owner is not None and owner != token:
                return False
            conn.execute("DELETE FROM estimate_draft WHERE token=?", (token,))
            return True

        return self._change(change)

    def keep(self, token: str) -> bool:
        """Set a copy aside for later, freeing the slot for new typing."""
        return self._move("estimate_draft", "kept_drafts", token)

    def reclaim(self, token: str) -> bool:
        """Make a copy the current entry's own again."""
        return self._move("kept_drafts", "estimate_draft", token)

    def _move(self, source: str, target: str, token: str) -> bool:
        def change(conn: Connection, owner: str | None) -> bool:
            if target == "estimate_draft" and owner is not None:
                if owner == token:
                    return True
                self._transfer(conn, target, source, owner)
            self._transfer(conn, source, target, token)
            return True

        return self._change(change)

    @staticmethod
    def _transfer(conn: Connection, source: str, target: str, token: str) -> None:
        slot = ("slot,", "1,") if target == "estimate_draft" else ("", "")
        conn.execute(
            f"INSERT INTO {target}({slot[0]}token,voucher_no,payload,updated_utc) "  # noqa: S608
            f"SELECT {slot[1]}token,voucher_no,payload,updated_utc "
            f"FROM {source} WHERE token=?",
            (token,),
        )
        conn.execute(f"DELETE FROM {source} WHERE token=?", (token,))  # noqa: S608

    def _change(self, change: Callable[[Connection, str | None], bool]) -> bool:
        """Run one change in its own transaction, given the slot's owner token."""
        conn = self._connection()
        if conn is None or self._maintenance() or conn.in_transaction:
            return False
        previous_timeout = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
        conn.execute("PRAGMA busy_timeout=50")
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT token FROM estimate_draft WHERE slot=1"
            ).fetchone()
            if not change(conn, row[0] if row else None):
                conn.rollback()
                return False
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.execute(f"PRAGMA busy_timeout={previous_timeout}")
