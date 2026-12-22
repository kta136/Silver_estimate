"""Silver-bar reads: SQL builders, list snapshots and the two query repositories."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Iterable,
    List,
    Optional,
    Sequence,
    cast,
)

from silverestimate.domain.numeric_policy import fixed_decimal
from silverestimate.domain.silver_bar_workspace import (
    BarListSnapshot,
    normalize_weight_prefix,
)
from silverestimate.persistence.errors import (
    open_connection,
    read_transaction,
    storage_errors,
)

if TYPE_CHECKING:
    from silverestimate.persistence.database_manager import DatabaseManager


class SilverBarRepositoryBase:
    """Provide connection access without sharing persistence operations."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager
        self._logger = getattr(db_manager, "logger", logging.getLogger(__name__))

    @staticmethod
    def _normalize_bar_ids(bar_ids: Iterable[int]) -> List[int]:
        normalized: List[int] = []
        seen: set[int] = set()
        for raw_bar_id in list(bar_ids or []):
            try:
                bar_id = int(raw_bar_id)
            except TypeError, ValueError:
                continue
            if bar_id <= 0 or bar_id in seen:
                continue
            seen.add(bar_id)
            normalized.append(bar_id)
        return normalized


@dataclass(frozen=True)
class SqlStatement:
    """A parametrized SQL statement."""

    query: str
    params: Sequence[Any]


def _register_weight_text(conn: Any) -> None:
    """Let queries compare weights as the tables show them.

    This matches the tables' HALF_UP representation, including legacy weights.
    """
    conn.create_function("bar_weight_text", 1, lambda n: fixed_decimal(n, 2))


def _history_filters(
    voucher_term: str, weight_text: str, status_text: str
) -> tuple[list[str], list[Any]]:
    conditions: List[str] = []
    params: List[Any] = []

    normalized_voucher = str(voucher_term or "").strip()
    if normalized_voucher:
        pattern = f"%{normalized_voucher}%"
        conditions.append(
            "(sb.estimate_voucher_no LIKE ? OR sb.estimate_voucher_no IN (SELECT voucher_no FROM estimates WHERE note LIKE ?))"
        )
        params.extend([pattern, pattern])

    if weight_text.strip():
        # The first digits of the weight, as in the Silver Bars weight box.
        conditions.append("bar_weight_text(sb.weight) LIKE ?")
        params.append(normalize_weight_prefix(weight_text) + "%")

    normalized_status = str(status_text or "").strip()
    if normalized_status and normalized_status != "All Statuses":
        conditions.append("sb.status = ?")
        params.append(normalized_status)

    return conditions, params


def build_history_bars_query(
    *,
    voucher_term: str = "",
    weight_text: str = "",
    status_text: str = "All Statuses",
) -> SqlStatement:
    """Build the history search query used by the history dialog worker.

    Raises ``ValueError`` for weight text that is not the start of a weight.
    """

    conditions, params = _history_filters(voucher_term, weight_text, status_text)

    query = (
        "SELECT "
        "sb.bar_id, sb.estimate_voucher_no, sb.weight, sb.purity, sb.fine_weight, "
        "sb.status, sb.date_added, sb.list_id, "
        "sbl.list_identifier, sbl.issued_date, "
        "e.note AS estimate_note "
        "FROM silver_bars sb "
        "LEFT JOIN silver_bar_lists sbl ON sb.list_id = sbl.list_id "
        "LEFT JOIN estimates e ON sb.estimate_voucher_no = e.voucher_no"
    )
    # Substring filters scan once and test matching voucher IDs before display joins.
    # The date-order index otherwise causes costly random lookups for every bar.
    if str(voucher_term or "").strip() and "sb.status = ?" not in conditions:
        query = query.replace(
            "FROM silver_bars sb ", "FROM silver_bars sb NOT INDEXED "
        )
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY COALESCE(sb.date_added, '') DESC, sb.bar_id DESC"
    return SqlStatement(query, tuple(params))


def search_weight_prefix(conn: Any, prefix: str) -> list[dict[str, Any]]:
    """Return every available bar whose weight starts with ``prefix``, or all of them."""
    query = """SELECT sb.*, e.note AS estimate_note
               FROM silver_bars sb LEFT JOIN estimates e
               ON e.voucher_no = sb.estimate_voucher_no
               WHERE sb.status = 'In Stock' AND sb.list_id IS NULL"""
    params: list[Any] = []
    if prefix.strip():
        _register_weight_text(conn)
        query += " AND bar_weight_text(sb.weight) LIKE ?"
        params.append(normalize_weight_prefix(prefix) + "%")
    query += " ORDER BY sb.weight, sb.bar_id"
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def read_list_snapshot(conn: Any, list_id: int) -> BarListSnapshot:
    """Caller holds a read or writer transaction for the entire snapshot."""
    details = conn.execute(
        "SELECT * FROM silver_bar_lists WHERE list_id = ?", (list_id,)
    ).fetchone()
    if details is None:
        raise ValueError("This list no longer exists. Open another list.")
    bars = conn.execute(
        """SELECT sb.*, e.note AS estimate_note FROM silver_bars sb
           LEFT JOIN estimates e ON e.voucher_no = sb.estimate_voucher_no
           WHERE sb.list_id = ? ORDER BY sb.bar_id""",
        (list_id,),
    ).fetchall()
    return BarListSnapshot(dict(details), tuple(dict(row) for row in bars))


SilverBarRow = Mapping[str, Any]


class SilverBarQueryRepository(SilverBarRepositoryBase):
    """Own every silver-bar and list read."""

    def get_list_snapshot(self, list_id: int) -> BarListSnapshot:
        with storage_errors(self._logger), read_transaction(self._db):
            return read_list_snapshot(self._db.conn, list_id)

    def get_silver_bars(
        self,
        *,
        status: Optional[str] = None,
        estimate_voucher_no: Optional[str] = None,
        unassigned_only: bool = False,
    ) -> list[SilverBarRow]:
        """Return matching bars, newest first.

        A failed read raises: an empty result always means that no bar matches.
        """
        query = (
            "SELECT sb.*, e.note AS estimate_note "
            "FROM silver_bars sb "
            "LEFT JOIN estimates e ON sb.estimate_voucher_no = e.voucher_no "
            "WHERE 1=1"
        )
        params: List[Any] = []
        if status:
            query += " AND sb.status = ?"
            params.append(status)
        if estimate_voucher_no:
            query += " AND sb.estimate_voucher_no LIKE ?"
            params.append(f"%{estimate_voucher_no}%")
        if unassigned_only:
            query += " AND sb.list_id IS NULL"
        query += " ORDER BY sb.date_added DESC, sb.bar_id DESC"
        with storage_errors(self._logger, "Could not read the silver bars"):
            _, cursor = open_connection(self._db)
            cursor.execute(query, params)
            return cast(list[SilverBarRow], cursor.fetchall())


class SilverBarsSnapshotRepository:
    """Execute read-only silver-bar queries against a standalone DB snapshot."""

    def __init__(
        self,
        connection_factory: Callable[[threading.Event | None], Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self._connection_factory = connection_factory
        self._cancel_event = cancel_event

    def _connect(self) -> Any:
        return self._connection_factory(self._cancel_event)

    def search_weight_prefix(self, prefix: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            return search_weight_prefix(conn, prefix)

    def get_list_snapshot(self, list_id: int) -> BarListSnapshot:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN")
            return read_list_snapshot(conn, list_id)

    def get_list_history(
        self, *, search_term: str = "", state: str = "All"
    ) -> list[dict[str, Any]]:
        """Return every saved list that matches, with its totals, newest first."""
        conditions = ["1 = 1"]
        params: list[Any] = []
        if search_term.strip():
            conditions.append("(l.list_identifier LIKE ? OR l.list_note LIKE ?)")
            params.extend([f"%{search_term.strip()}%"] * 2)
        if state in ("Active", "Issued"):
            conditions.append(
                "l.issued_date IS NULL"
                if state == "Active"
                else "l.issued_date IS NOT NULL"
            )
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"""SELECT l.*, COUNT(sb.bar_id) AS bar_count,
                       COALESCE(SUM(sb.weight), 0) AS weight,
                       COALESCE(SUM(sb.fine_weight), 0) AS fine_weight
                FROM silver_bar_lists l
                LEFT JOIN silver_bars sb ON sb.list_id = l.list_id
                WHERE {" AND ".join(conditions)}
                GROUP BY l.list_id ORDER BY l.list_id DESC""",  # noqa: S608
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def search_history_bars(
        self,
        *,
        voucher_term: str = "",
        weight_text: str = "",
        status_text: str = "All Statuses",
    ) -> list[dict[str, Any]]:
        """Return every bar that matches, latest added first."""
        statement = build_history_bars_query(
            voucher_term=voucher_term,
            weight_text=weight_text,
            status_text=status_text,
        )
        with closing(self._connect()) as conn:
            _register_weight_text(conn)
            rows = conn.execute(statement.query, statement.params).fetchall()
        return [dict(row) for row in rows]


__all__ = [
    "SilverBarQueryRepository",
    "SilverBarRepositoryBase",
    "SilverBarsSnapshotRepository",
    "SqlStatement",
    "build_history_bars_query",
    "read_list_snapshot",
    "search_weight_prefix",
]
