"""Item repository handling CRUD operations for the items table."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable, Optional, cast

from silverestimate.domain.item_validation import ItemValidationError, validate_item
from silverestimate.domain.pagination import ItemCursor, Page
from silverestimate.infrastructure.item_cache import ItemCacheController
from silverestimate.persistence.database_driver import dbapi as sqlite3

if TYPE_CHECKING:
    from silverestimate.persistence.database_manager import DatabaseManager

ITEM_CATALOG_COLUMNS = "code, name, tunch, purity, wage_type, wage_rate"

# Items with the term at the start of the code, name or Tunch come before items
# that only contain it.
_MATCHES = (
    r"(code LIKE ? ESCAPE '\' OR name LIKE ? ESCAPE '\' OR tunch LIKE ? ESCAPE '\')"
)
_RANK = f"CASE WHEN {_MATCHES} THEN 0 ELSE 1 END"


@dataclass(frozen=True)
class RankedItemCursor(ItemCursor):
    """A place in search results, where the better matches come first."""

    rank: int = 0


def fetch_item_catalog_rows(
    cursor: sqlite3.Cursor,
    search_term: str,
) -> list[Any]:
    """Return every item that matches, in the order the item master lists them."""
    page = fetch_item_catalog_page(cursor, search_term, limit=5000)
    rows = list(page.items)
    while page.next_cursor is not None:
        page = fetch_item_catalog_page(
            cursor,
            search_term,
            page_cursor=page.next_cursor,
            include_total=False,
            limit=5000,
        )
        rows.extend(page.items)
    return rows


def fetch_item_catalog_page(
    cursor: sqlite3.Cursor,
    search_term: str,
    *,
    page_cursor: ItemCursor | None = None,
    include_total: bool = True,
    limit: int = 1000,
) -> Page[dict[str, Any], ItemCursor]:
    """Return one keyset-ordered item-master page and its total match count.

    A term matches anywhere in the code, name or Tunch, whatever its case.
    """
    page_size = max(1, min(int(limit), 5000))
    term = (search_term or "").strip()
    where_sql, rank_sql = "1=1", "0"
    where_params: list[Any] = []
    rank_params: list[Any] = []

    if term:
        # The characters LIKE treats as wildcards are searched for as typed.
        literal = "".join(f"\\{char}" if char in "\\%_" else char for char in term)
        where_sql, rank_sql = _MATCHES, _RANK
        where_params = [f"%{literal}%"] * 3
        rank_params = [f"{literal}%"] * 3

    total = None
    if include_total:
        cursor.execute(f"SELECT COUNT(*) FROM items WHERE {where_sql}", where_params)  # noqa: S608
        count_row = cursor.fetchone()
        total = int(count_row[0]) if count_row else 0

    after_sql = "1=1"
    after_params: list[Any] = []
    if page_cursor is not None:
        after_sql = (
            "(match_rank > ? OR (match_rank = ? AND (UPPER(code) > ? OR "
            "(UPPER(code) = ? AND code > ? COLLATE BINARY))))"
        )
        rank = page_cursor.rank if isinstance(page_cursor, RankedItemCursor) else 0
        after_params = [
            rank,
            rank,
            page_cursor.normalized_code,
            page_cursor.normalized_code,
            page_cursor.code,
        ]
    cursor.execute(
        f"""
        SELECT * FROM (
            SELECT {ITEM_CATALOG_COLUMNS}, {rank_sql} AS match_rank
            FROM items
            WHERE {where_sql}
        )
        WHERE {after_sql}
        ORDER BY match_rank, UPPER(code), code COLLATE BINARY
        LIMIT ?
        """,  # noqa: S608
        [*rank_params, *where_params, *after_params, page_size + 1],
    )
    fetched = [dict(row) for row in cursor.fetchall()]
    ranks = [int(row.pop("match_rank")) for row in fetched]
    has_more = len(fetched) > page_size
    rows = fetched[:page_size]
    next_cursor = None
    if has_more and rows:
        last_code = str(rows[-1].get("code", "") or "")
        next_cursor = RankedItemCursor(
            last_code.upper(), last_code, ranks[page_size - 1]
        )
    return Page(items=tuple(rows), total=total, next_cursor=next_cursor)


class ItemsRepository:
    """Encapsulate item-related database operations."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager
        self._logger = getattr(db_manager, "logger", logging.getLogger(__name__))
        self._fallback_cache: dict[str, dict[str, Any]] = {}

    @property
    def _conn(self) -> Optional[sqlite3.Connection]:
        return getattr(self._db, "conn", None)

    @property
    def _cache_controller(self) -> ItemCacheController | None:
        return cast(
            ItemCacheController | None,
            getattr(self._db, "item_cache_controller", None),
        )

    @property
    def _cursor(self) -> Optional[sqlite3.Cursor]:
        return getattr(self._db, "cursor", None)

    def get_item_by_code(self, code: str) -> Optional[dict[str, Any]]:
        cursor = self._cursor
        if not cursor:
            return None
        try:
            key = (code or "").upper()
            cache_ctrl = self._cache_controller
            if cache_ctrl:
                cached = cache_ctrl.get(code)
                if cached is not None:
                    return self._normalize_row(cached)
            else:
                cached = self._fallback_cache.get(key)
                if cached is not None:
                    return self._normalize_row(cached)

            cursor.execute("SELECT * FROM items WHERE code = ? COLLATE NOCASE", (code,))
            row = cursor.fetchone()
            if row is None:
                return None

            normalized = self._normalize_row(row)
            if normalized is None:
                return None
            if cache_ctrl:
                cache_ctrl.store(code, normalized)
            else:
                self._fallback_cache[key] = normalized
            return normalized
        except sqlite3.Error as exc:
            self._logger.error("DB Error get_item_by_code: %s", exc, exc_info=True)
            return None

    def search_items(self, search_term: str) -> list[sqlite3.Row]:
        cursor = self._cursor
        if not cursor:
            return []
        try:
            return fetch_item_catalog_rows(cursor, search_term)
        except sqlite3.Error as exc:
            self._logger.error("DB Error search_items: %s", exc, exc_info=True)
            return []

    def search_items_page(
        self,
        search_term: str,
        *,
        cursor: ItemCursor | None = None,
        limit: int = 1000,
    ) -> Page[dict[str, Any], ItemCursor]:
        db_cursor = self._cursor
        if not db_cursor:
            return Page(items=(), total=0, next_cursor=None)
        return fetch_item_catalog_page(
            db_cursor,
            search_term,
            page_cursor=cursor,
            limit=limit,
        )

    def search_items_for_selection(
        self, search_term: str, *, limit: int = 500
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return ranked item matches for item-selection dialogs.

        Results are capped to ``limit`` rows and ordered to prioritize:
        1) code prefix matches, 2) name prefix matches,
        3) code contains matches, 4) name contains matches.
        """
        cursor = self._cursor
        if not cursor:
            return [], False

        try:
            limit_i = int(limit)
        except TypeError, ValueError:
            limit_i = 500
        if limit_i < 1:
            limit_i = 1
        if limit_i > 5000:
            limit_i = 5000
        fetch_size = limit_i + 1

        term = (search_term or "").strip()
        try:
            if not term:
                cursor.execute(
                    "SELECT code, name, tunch, purity, wage_type, wage_rate "
                    "FROM items ORDER BY code COLLATE NOCASE LIMIT ?",
                    (fetch_size,),
                )
                rows = cursor.fetchall()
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
                rows = cursor.fetchall()
        except sqlite3.Error as exc:
            self._logger.error(
                "DB Error search_items_for_selection: %s", exc, exc_info=True
            )
            return [], False

        truncated = len(rows) > limit_i
        if truncated:
            rows = rows[:limit_i]
        return list(rows), truncated

    def get_all_items(self) -> list[sqlite3.Row]:
        cursor = self._cursor
        if not cursor:
            return []
        try:
            return fetch_item_catalog_rows(cursor, "")
        except sqlite3.Error as exc:
            self._logger.error("DB Error get_all_items: %s", exc, exc_info=True)
            return []

    def get_items_by_codes(self, codes: Iterable[str]) -> dict[str, dict[str, Any]]:
        cursor = self._cursor
        if not cursor:
            return {}

        normalized_codes = list(
            dict.fromkeys(
                code
                for code in (
                    str(raw_code or "").strip().upper() for raw_code in (codes or [])
                )
                if code
            )
        )
        if not normalized_codes:
            return {}

        rows_by_code: dict[str, dict[str, Any]] = {}
        chunk_size = 900
        for start in range(0, len(normalized_codes), chunk_size):
            chunk = normalized_codes[start : start + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            try:
                cursor.execute(
                    f"SELECT {ITEM_CATALOG_COLUMNS} FROM items WHERE UPPER(code) IN ({placeholders})",  # noqa: S608
                    chunk,
                )
                for row in cursor.fetchall():
                    normalized = self._normalize_row(row)
                    if normalized is None:
                        continue
                    code = str(normalized.get("code", "") or "").strip().upper()
                    if not code:
                        continue
                    rows_by_code[code] = normalized
            except sqlite3.Error as exc:
                self._logger.error(
                    "DB Error get_items_by_codes: %s", exc, exc_info=True
                )
                return {}

        cache_ctrl = self._cache_controller
        if cache_ctrl:
            for code, row in rows_by_code.items():
                cache_ctrl.store(code, row)
        else:
            self._fallback_cache.update(rows_by_code)
        return rows_by_code

    def add_item(
        self,
        code: str,
        name: str,
        purity: float,
        wage_type: str,
        wage_rate: float,
        tunch: object = None,
    ) -> bool:
        conn, cursor = self._conn, self._cursor
        if not conn or not cursor:
            return False
        try:
            validated = validate_item(
                code=code,
                name=name,
                purity=purity,
                wage_type=wage_type,
                wage_rate=wage_rate,
                tunch=tunch,
            )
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
            conn.commit()
            self._invalidate_cache(validated.code)
            return True
        except ItemValidationError as exc:
            self._logger.warning("Rejected invalid item payload: %s", exc)
            return False
        except sqlite3.Error as exc:
            self._logger.error("DB Error adding item: %s", exc, exc_info=True)
            conn.rollback()
            return False

    def update_item(
        self,
        code: str,
        name: str,
        purity: float,
        wage_type: str,
        wage_rate: float,
        tunch: object = None,
    ) -> bool:
        conn, cursor = self._conn, self._cursor
        if not conn or not cursor:
            return False
        try:
            validated = validate_item(
                code=code,
                name=name,
                purity=purity,
                wage_type=wage_type,
                wage_rate=wage_rate,
                tunch=tunch,
            )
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
            conn.commit()
            if cursor.rowcount > 0:
                self._invalidate_cache(validated.code)
                return True
            return False
        except ItemValidationError as exc:
            self._logger.warning("Rejected invalid item update: %s", exc)
            return False
        except sqlite3.Error as exc:
            self._logger.error("DB Error updating item: %s", exc, exc_info=True)
            conn.rollback()
            return False

    def upsert_item_catalog(
        self,
        items: Iterable[dict[str, Any]],
        *,
        replace_existing: bool = False,
    ) -> Optional[dict[str, int]]:
        """Synchronize item catalog rows in one transaction."""
        conn, cursor = self._conn, self._cursor
        self._db.last_error = None
        if not conn or not cursor:
            return None

        normalized_items = []
        seen_codes: set[str] = set()
        try:
            for raw_item in items or []:
                payload = raw_item if isinstance(raw_item, dict) else dict(raw_item)
                validated = validate_item(
                    code=str(payload.get("code", "") or ""),
                    name=str(payload.get("name", "") or ""),
                    purity=payload.get("purity", 0.0),
                    wage_type=str(payload.get("wage_type", "") or ""),
                    wage_rate=payload.get("wage_rate", 0.0),
                    tunch=payload.get("tunch"),
                )
                if validated.code in seen_codes:
                    self._db.last_error = f"Duplicate item code '{validated.code}'."
                    self._logger.warning(
                        "Rejected item catalog payload with duplicate code %s",
                        validated.code,
                    )
                    return None
                seen_codes.add(validated.code)
                normalized_items.append(validated)
        except (ItemValidationError, TypeError, ValueError) as exc:
            self._db.last_error = f"Invalid item catalog: {exc}"
            self._logger.warning("Rejected invalid item catalog payload: %s", exc)
            return None

        deleted = 0
        transaction_started = False
        try:
            conn.execute("BEGIN IMMEDIATE")
            transaction_started = True
            existing_codes = self._load_all_item_codes()
            obsolete_codes = existing_codes - seen_codes if replace_existing else set()
            self._ensure_item_snapshots(cursor, obsolete_codes)
            inserted = sum(item.code not in existing_codes for item in normalized_items)
            updated = len(normalized_items) - inserted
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

            if replace_existing:
                deleted = self._delete_codes(cursor, obsolete_codes)

            conn.commit()
            transaction_started = False
        except Exception as exc:
            self._db.last_error = f"Item catalog import was not applied: {exc}"
            self._logger.error(
                "DB Error upserting item catalog: %s", exc, exc_info=True
            )
            return None
        finally:
            if transaction_started:
                conn.rollback()

        cursor.execute(f"SELECT {ITEM_CATALOG_COLUMNS} FROM items")  # noqa: S608
        catalog_rows = [dict(row) for row in cursor.fetchall()]
        cache_controller = self._cache_controller
        if cache_controller and hasattr(cache_controller, "replace_all"):
            cache_controller.replace_all(catalog_rows)
        else:
            self._fallback_cache = {
                str(row.get("code", "") or "").upper(): row
                for row in catalog_rows
                if row.get("code")
            }
        return {
            "inserted": inserted,
            "updated": updated,
            "deleted": deleted,
            "total": len(normalized_items),
        }

    def delete_item(self, code: str) -> bool:
        conn, cursor = self._conn, self._cursor
        self._db.last_error = None
        if not conn or not cursor:
            return False
        transaction_started = False
        try:
            conn.execute("BEGIN IMMEDIATE")
            transaction_started = True
            self._ensure_item_snapshots(cursor, {code.strip().upper()})
            cursor.execute("DELETE FROM items WHERE code = ?", (code,))
            conn.commit()
            transaction_started = False
            if cursor.rowcount > 0:
                self._invalidate_cache(code)
                return True
            return False
        except Exception as exc:
            self._db.last_error = f"Could not delete item '{code}': {exc}"
            self._logger.error("DB Error deleting item: %s", exc, exc_info=True)
            return False
        finally:
            if transaction_started:
                conn.rollback()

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

    def _invalidate_cache(self, code: str) -> None:
        try:
            cache_ctrl = self._cache_controller
            if cache_ctrl:
                cache_ctrl.invalidate(code)
            else:
                self._fallback_cache.pop((code or "").upper(), None)
        except Exception as exc:
            self._logger.debug("Failed to invalidate item cache for %s: %s", code, exc)

    @staticmethod
    def _normalize_row(row: Any) -> Optional[dict[str, Any]]:
        if row is None:
            return None
        if isinstance(row, dict):
            return row
        try:
            return dict(row)
        except Exception:
            return None

    def _load_all_item_codes(self) -> set[str]:
        cursor = self._cursor
        if not cursor:
            return set()
        cursor.execute("SELECT code FROM items")
        return {
            str(row[0] or "").strip().upper()
            for row in cursor.fetchall()
            if row and str(row[0] or "").strip()
        }

    def _delete_codes(self, cursor: sqlite3.Cursor, codes: set[str]) -> int:
        if not codes:
            return 0

        deleted = 0
        chunk = 900
        normalized_codes = sorted(codes)
        for start in range(0, len(normalized_codes), chunk):
            code_chunk = normalized_codes[start : start + chunk]
            placeholders = ",".join("?" for _ in code_chunk)
            cursor.execute(
                f"DELETE FROM items WHERE UPPER(code) IN ({placeholders})",  # noqa: S608
                code_chunk,
            )
            deleted += max(cursor.rowcount, 0)
        return deleted
