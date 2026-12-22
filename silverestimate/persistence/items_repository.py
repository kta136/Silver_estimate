"""Item repository handling CRUD operations for the items table."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Iterable

from silverestimate.domain.item_validation import ValidatedItem, validate_item
from silverestimate.persistence.database_driver import dbapi as sqlite3
from silverestimate.persistence.errors import (
    RefusedError,
    open_connection,
    storage_errors,
    write_transaction,
)

if TYPE_CHECKING:
    from silverestimate.persistence.database_manager import DatabaseManager

ITEM_CATALOG_COLUMNS = "code, name, tunch, purity, wage_type, wage_rate"

# Items with the term at the start of the code, name or Tunch come before items
# that only contain it.
_MATCHES = (
    r"(code LIKE ? ESCAPE '\' OR name LIKE ? ESCAPE '\' OR tunch LIKE ? ESCAPE '\')"
)


def fetch_item_catalog_rows(
    cursor: sqlite3.Cursor, search_term: str
) -> list[dict[str, Any]]:
    """Return every item that matches, in the order the item master lists them.

    A term matches anywhere in the code, name or Tunch, whatever its case.
    """
    term = (search_term or "").strip()
    where_sql, order_sql = "1=1", ""
    params: list[Any] = []
    if term:
        # The characters LIKE treats as wildcards are searched for as typed.
        literal = "".join(f"\\{char}" if char in "\\%_" else char for char in term)
        where_sql, order_sql = _MATCHES, f"CASE WHEN {_MATCHES} THEN 0 ELSE 1 END, "
        params = [*[f"%{literal}%"] * 3, *[f"{literal}%"] * 3]
    cursor.execute(
        f"SELECT {ITEM_CATALOG_COLUMNS} FROM items WHERE {where_sql} "  # noqa: S608
        f"ORDER BY {order_sql}UPPER(code), code COLLATE BINARY",
        params,
    )
    return [dict(row) for row in cursor.fetchall()]


class ItemsRepository:
    """Encapsulate item-related database operations."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager
        self._logger = getattr(db_manager, "logger", logging.getLogger(__name__))

    def get_item_by_code(self, code: str) -> dict[str, Any] | None:
        """Return the item with this code, or None when there is no such item."""
        with storage_errors(self._logger, f"Could not look up item '{code}'"):
            _, cursor = open_connection(self._db)
            cursor.execute("SELECT * FROM items WHERE code = ? COLLATE NOCASE", (code,))
            row = cursor.fetchone()
        return None if row is None else dict(row)

    def search_items_for_selection(
        self, search_term: str, *, limit: int = 500
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return ranked item matches for item-selection dialogs.

        Results are capped to ``limit`` rows and ordered to prioritize:
        1) code prefix matches, 2) name prefix matches,
        3) code contains matches, 4) name contains matches.
        """
        limit = max(1, min(int(limit), 5000))
        fetch_size = limit + 1
        term = (search_term or "").strip()
        with storage_errors(self._logger, "Could not search the items"):
            _, cursor = open_connection(self._db)
            if not term:
                cursor.execute(
                    "SELECT code, name, tunch, purity, wage_type, wage_rate "
                    "FROM items ORDER BY code COLLATE NOCASE LIMIT ?",
                    (fetch_size,),
                )
            else:
                prefix = f"{term}%"
                contains = f"%{term}%"
                cursor.execute(
                    """
                    SELECT code, name, tunch, purity, wage_type, wage_rate
                    FROM items
                    WHERE code LIKE ? COLLATE NOCASE OR name LIKE ? COLLATE NOCASE
                    ORDER BY
                        CASE
                            WHEN code LIKE ? COLLATE NOCASE THEN 0
                            WHEN name LIKE ? COLLATE NOCASE THEN 1
                            WHEN code LIKE ? COLLATE NOCASE THEN 2
                            WHEN name LIKE ? COLLATE NOCASE THEN 3
                            ELSE 4
                        END,
                        code COLLATE NOCASE
                    LIMIT ?
                    """,
                    (
                        contains,
                        contains,
                        prefix,
                        prefix,
                        contains,
                        contains,
                        fetch_size,
                    ),
                )
            rows = [dict(row) for row in cursor.fetchall()]
        return rows[:limit], len(rows) > limit

    def get_items_by_codes(self, codes: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Return the items that exist, by code; codes without an item are left out."""
        wanted = list(
            dict.fromkeys(
                code
                for code in (str(raw or "").strip().upper() for raw in (codes or []))
                if code
            )
        )
        rows_by_code: dict[str, dict[str, Any]] = {}
        if not wanted:
            return rows_by_code
        with storage_errors(self._logger, "Could not look up the items"):
            _, cursor = open_connection(self._db)
            for start in range(0, len(wanted), 900):
                chunk = wanted[start : start + 900]
                placeholders = ",".join("?" for _ in chunk)
                cursor.execute(
                    f"SELECT {ITEM_CATALOG_COLUMNS} FROM items WHERE UPPER(code) IN ({placeholders})",  # noqa: S608
                    chunk,
                )
                for row in cursor.fetchall():
                    rows_by_code[str(row["code"]).strip().upper()] = dict(row)
        return rows_by_code

    def add_item(
        self,
        code: str,
        name: str,
        purity: float,
        wage_type: str,
        wage_rate: float,
        tunch: object = None,
    ) -> None:
        with storage_errors(self._logger, f"Could not add item '{code}'"):
            validated = validate_item(
                code=code,
                name=name,
                purity=purity,
                wage_type=wage_type,
                wage_rate=wage_rate,
                tunch=tunch,
            )
            with write_transaction(self._db) as cursor:
                cursor.execute(
                    "INSERT INTO items "
                    "(code, name, purity, wage_type, wage_rate, tunch) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        validated.code,
                        validated.name,
                        validated.purity,
                        validated.wage_type,
                        validated.wage_rate,
                        validated.tunch,
                    ),
                )

    def update_item(
        self,
        code: str,
        name: str,
        purity: float,
        wage_type: str,
        wage_rate: float,
        tunch: object = None,
    ) -> None:
        with storage_errors(self._logger, f"Could not save item '{code}'"):
            validated = validate_item(
                code=code,
                name=name,
                purity=purity,
                wage_type=wage_type,
                wage_rate=wage_rate,
                tunch=tunch,
            )
            with write_transaction(self._db) as cursor:
                cursor.execute(
                    "UPDATE items SET name = ?, purity = ?, wage_type = ?, "
                    "wage_rate = ?, tunch = ? WHERE code = ?",
                    (
                        validated.name,
                        validated.purity,
                        validated.wage_type,
                        validated.wage_rate,
                        validated.tunch,
                        validated.code,
                    ),
                )
                if cursor.rowcount < 1:
                    raise RefusedError(f"Item '{validated.code}' was not found.")

    def upsert_item_catalog(
        self,
        items: Iterable[dict[str, Any]],
        *,
        replace_existing: bool = False,
    ) -> dict[str, int]:
        """Synchronize item catalog rows in one transaction."""
        normalized_items: list[ValidatedItem] = []
        seen_codes: set[str] = set()
        try:
            for raw_item in items or []:
                payload = dict(raw_item)
                validated = validate_item(
                    code=str(payload.get("code", "") or ""),
                    name=str(payload.get("name", "") or ""),
                    purity=payload.get("purity", 0.0),
                    wage_type=str(payload.get("wage_type", "") or ""),
                    wage_rate=payload.get("wage_rate", 0.0),
                    tunch=payload.get("tunch"),
                )
                if validated.code in seen_codes:
                    raise RefusedError(f"Duplicate item code '{validated.code}'.")
                seen_codes.add(validated.code)
                normalized_items.append(validated)
        except (TypeError, ValueError) as exc:
            raise RefusedError(f"Invalid item catalog: {exc}") from exc

        with (
            storage_errors(self._logger, "Item catalog import was not applied"),
            write_transaction(self._db) as cursor,
        ):
            existing_codes = self._load_all_item_codes(cursor)
            obsolete_codes = existing_codes - seen_codes if replace_existing else set()
            self._ensure_item_snapshots(cursor, obsolete_codes)
            inserted = sum(item.code not in existing_codes for item in normalized_items)
            cursor.executemany(
                """
                INSERT INTO items (code, name, purity, wage_type, wage_rate, tunch)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    name = excluded.name,
                    purity = excluded.purity,
                    wage_type = excluded.wage_type,
                    wage_rate = excluded.wage_rate,
                    tunch = excluded.tunch
                """,
                [
                    (
                        item.code,
                        item.name,
                        item.purity,
                        item.wage_type,
                        item.wage_rate,
                        item.tunch,
                    )
                    for item in normalized_items
                ],
            )
            deleted = self._delete_codes(cursor, obsolete_codes)
        return {
            "inserted": inserted,
            "updated": len(normalized_items) - inserted,
            "deleted": deleted,
            "total": len(normalized_items),
        }

    def delete_item(self, code: str) -> None:
        with (
            storage_errors(self._logger, f"Could not delete item '{code}'"),
            write_transaction(self._db) as cursor,
        ):
            self._ensure_item_snapshots(cursor, {code.strip().upper()})
            cursor.execute("DELETE FROM items WHERE code = ?", (code,))
            if cursor.rowcount < 1:
                raise RefusedError(f"Item '{code}' was not found.")

    # --- helpers -----------------------------------------------------------------

    @staticmethod
    def _ensure_item_snapshots(cursor: sqlite3.Cursor, codes: set[str]) -> None:
        normalized = sorted(codes)
        referenced: list[str] = []
        for start in range(0, len(normalized), 900):
            chunk = normalized[start : start + 900]
            placeholders = ",".join("?" for _ in chunk)
            cursor.execute(
                f"SELECT code FROM items WHERE UPPER(code) IN ({placeholders}) "  # noqa: S608
                "AND EXISTS (SELECT 1 FROM estimate_items WHERE item_code = items.code "
                "AND (item_code_snapshot IS NULL OR snapshot_version < 1))",
                chunk,
            )
            referenced.extend(str(row[0]) for row in cursor.fetchall())
        if referenced:
            raise ValueError(
                "Items with incomplete saved estimate snapshots cannot be removed: "
                + ", ".join(sorted(referenced))
                + ". Repair these snapshots before removing the catalog codes."
            )

    @staticmethod
    def _load_all_item_codes(cursor: sqlite3.Cursor) -> set[str]:
        cursor.execute("SELECT code FROM items")
        return {
            str(row[0] or "").strip().upper()
            for row in cursor.fetchall()
            if str(row[0] or "").strip()
        }

    @staticmethod
    def _delete_codes(cursor: sqlite3.Cursor, codes: set[str]) -> int:
        deleted = 0
        normalized_codes = sorted(codes)
        for start in range(0, len(normalized_codes), 900):
            chunk = normalized_codes[start : start + 900]
            placeholders = ",".join("?" for _ in chunk)
            cursor.execute(
                f"DELETE FROM items WHERE UPPER(code) IN ({placeholders})",  # noqa: S608
                chunk,
            )
            deleted += max(cursor.rowcount, 0)
        return deleted
