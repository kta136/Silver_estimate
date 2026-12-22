"""Silver-bar writes: all-or-nothing list editing."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, TypeVar
from uuid import uuid4

from silverestimate.domain.numeric_policy import decimal_value
from silverestimate.domain.silver_bar_workspace import BarListSnapshot
from silverestimate.persistence.errors import storage_errors, write_transaction
from silverestimate.persistence.silver_bar_query_repository import (
    SilverBarRepositoryBase,
    read_list_snapshot,
)

T = TypeVar("T")


class SilverBarCommandRepository(SilverBarRepositoryBase):
    """Transactional list editing."""

    def _workspace_write(self, operation: Callable[[Any], T]) -> T:
        with storage_errors(self._logger), write_transaction(self._db):
            return operation(self._db.conn)

    @staticmethod
    def _active_snapshot(conn: Any, list_id: int) -> BarListSnapshot:
        snapshot = read_list_snapshot(conn, list_id)
        if snapshot.issued:
            raise ValueError(
                "This list has been issued. Reactivate it from history first."
            )
        if any(bar["status"] != "Assigned" for bar in snapshot.bars):
            raise ValueError("The list's bar statuses have changed. Refresh the list.")
        return snapshot

    @staticmethod
    def _record_transfer(
        conn: Any, bar_id: int, list_id: int, old: str, new: str, note: str
    ) -> None:
        conn.execute(
            """INSERT INTO bar_transfers
               (transfer_no,date,silver_bar_id,list_id,from_status,to_status,notes)
               VALUES (?,?,?,?,?,?,?)""",
            (
                uuid4().hex,
                datetime.now().isoformat(" "),
                bar_id,
                list_id,
                old,
                new,
                note,
            ),
        )

    @staticmethod
    def _next_list_identifier(conn: Any) -> str:
        """Number the day's lists in order, never giving a number out twice.

        The last number is remembered apart from the lists, so one that was once
        shown or printed is not used again after its list is deleted.
        """
        day = f"{datetime.now():%Y%m%d}"
        conn.execute(
            "INSERT INTO bar_list_numbers (day, last_number) VALUES (?, 1) "
            "ON CONFLICT(day) DO UPDATE SET last_number = last_number + 1",
            (day,),
        )
        number = conn.execute(
            "SELECT last_number FROM bar_list_numbers WHERE day = ?", (day,)
        ).fetchone()[0]
        return f"L-{day}-{number:03d}"

    def add_bars_to_list(
        self, bar_ids: Iterable[int], list_id: int | None = None, note: str = ""
    ) -> BarListSnapshot:
        ids = self._normalize_bar_ids(bar_ids)

        def add(conn: Any) -> BarListSnapshot:
            target = list_id
            if not ids:
                raise ValueError("Choose at least one available bar.")
            if target is not None:
                self._active_snapshot(conn, target)
            for bar_id in ids:
                row = conn.execute(
                    "SELECT * FROM silver_bars WHERE bar_id = ?", (bar_id,)
                ).fetchone()
                if (
                    row is None
                    or row["status"] != "In Stock"
                    or row["list_id"] is not None
                ):
                    raise ValueError(
                        f"Bar {bar_id} is no longer available. Choose another match."
                    )
                for field in ("weight", "purity", "fine_weight"):
                    if decimal_value(row[field]) < 0:
                        raise ValueError(f"Bar {bar_id} has an invalid {field}.")
            if target is None:
                identifier = self._next_list_identifier(conn)
                result = conn.execute(
                    "INSERT INTO silver_bar_lists (list_identifier,creation_date,list_note) VALUES (?,?,?)",
                    (identifier, datetime.now().isoformat(" "), note),
                )
                target = int(result.lastrowid)
            for bar_id in ids:
                conn.execute(
                    "UPDATE silver_bars SET status = 'Assigned', list_id = ? WHERE bar_id = ?",
                    (target, bar_id),
                )
                self._record_transfer(
                    conn, bar_id, target, "In Stock", "Assigned", "Added to list"
                )
            return read_list_snapshot(conn, target)

        return self._workspace_write(add)

    def remove_list_bars(
        self, list_id: int, bar_ids: Iterable[int] | None = None
    ) -> BarListSnapshot:
        ids = None if bar_ids is None else self._normalize_bar_ids(bar_ids)

        def remove(conn: Any) -> BarListSnapshot:
            snapshot = self._active_snapshot(conn, list_id)
            present = {int(bar["bar_id"]) for bar in snapshot.bars}
            selected = present if ids is None else set(ids)
            if not selected.issubset(present):
                raise ValueError(
                    "A selected bar no longer belongs to this list. Refresh it."
                )
            self._release(conn, list_id, selected)
            return read_list_snapshot(conn, list_id)

        return self._workspace_write(remove)

    def _release(self, conn: Any, list_id: int, ids: Iterable[int]) -> None:
        for bar_id in ids:
            conn.execute(
                "UPDATE silver_bars SET status = 'In Stock', list_id = NULL WHERE bar_id = ?",
                (bar_id,),
            )
            self._record_transfer(
                conn, bar_id, list_id, "Assigned", "In Stock", "Removed from list"
            )

    def delete_active_list(self, list_id: int) -> int:
        def delete(conn: Any) -> int:
            snapshot = self._active_snapshot(conn, list_id)
            self._release(conn, list_id, (int(bar["bar_id"]) for bar in snapshot.bars))
            conn.execute("DELETE FROM silver_bar_lists WHERE list_id = ?", (list_id,))
            return list_id

        return self._workspace_write(delete)

    def save_active_list_note(self, list_id: int, note: str) -> BarListSnapshot:
        def save(conn: Any) -> BarListSnapshot:
            self._active_snapshot(conn, list_id)
            conn.execute(
                "UPDATE silver_bar_lists SET list_note = ? WHERE list_id = ?",
                (note, list_id),
            )
            return read_list_snapshot(conn, list_id)

        return self._workspace_write(save)

    def issue_printed_list(self, list_id: int, signature: str) -> BarListSnapshot:
        def issue(conn: Any) -> BarListSnapshot:
            snapshot = self._active_snapshot(conn, list_id)
            if not snapshot.bars:
                raise ValueError("An empty list cannot be issued.")
            if snapshot.signature != signature:
                raise ValueError(
                    "This list changed after printing. Print its current contents before issuing."
                )
            conn.execute(
                "UPDATE silver_bar_lists SET issued_date = ? WHERE list_id = ?",
                (datetime.now().isoformat(" "), list_id),
            )
            for bar in snapshot.bars:
                bar_id = int(bar["bar_id"])
                conn.execute(
                    "UPDATE silver_bars SET status = 'Issued' WHERE bar_id = ?",
                    (bar_id,),
                )
                self._record_transfer(
                    conn, bar_id, list_id, "Assigned", "Issued", "Issued after printing"
                )
            return read_list_snapshot(conn, list_id)

        return self._workspace_write(issue)

    def reactivate_list(self, list_id: int) -> BarListSnapshot:
        def reactivate(conn: Any) -> BarListSnapshot:
            snapshot = read_list_snapshot(conn, list_id)
            if not snapshot.issued or any(
                bar["status"] != "Issued" for bar in snapshot.bars
            ):
                raise ValueError(
                    "Only an issued list with unchanged bar statuses can be reactivated."
                )
            conn.execute(
                "UPDATE silver_bar_lists SET issued_date = NULL WHERE list_id = ?",
                (list_id,),
            )
            for bar in snapshot.bars:
                bar_id = int(bar["bar_id"])
                conn.execute(
                    "UPDATE silver_bars SET status = 'Assigned' WHERE bar_id = ?",
                    (bar_id,),
                )
                self._record_transfer(
                    conn, bar_id, list_id, "Issued", "Assigned", "List reactivated"
                )
            return read_list_snapshot(conn, list_id)

        return self._workspace_write(reactivate)


__all__ = [
    "SilverBarCommandRepository",
]
