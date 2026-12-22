"""Estimate repository handling header and item CRUD operations."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Iterable, List, Optional

from silverestimate.domain.estimate_save import EstimateSaveResult
from silverestimate.domain.estimate_validation import (
    SQLITE_MAX_INTEGER,
    validate_estimate,
)
from silverestimate.domain.voucher_deletion import (
    VoucherDeletionPreview,
    VoucherDeletionRange,
    VoucherDeletionResult,
)
from silverestimate.persistence.database_driver import dbapi as sqlite3
from silverestimate.persistence.errors import (
    RefusedError,
    StorageError,
    open_connection,
    read_transaction,
    storage_errors,
    write_transaction,
)
from silverestimate.persistence.silver_bar_synchronization_repository import (
    BarReconciliationPlan,
    SilverBarSynchronizationRepository,
)
from silverestimate.persistence.voucher_deletion_repository import (
    PROTECTED_BAR_SQL,
    VoucherDeletionRepository,
)

if TYPE_CHECKING:
    from silverestimate.persistence.database_manager import DatabaseManager


def fetch_estimate_history(
    cursor: sqlite3.Cursor,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    voucher_search: str | None = None,
) -> list[dict[str, Any]]:
    """Return the stored header of every estimate that matches, newest number first."""
    conditions = ["1=1"]
    params: list[Any] = []
    if date_from:
        conditions.append("date >= ?")
        params.append(date_from)
    if date_to:
        conditions.append("date <= ?")
        params.append(date_to)
    normalized_search = str(voucher_search or "").strip()
    if normalized_search:
        conditions.append("voucher_no LIKE ? COLLATE NOCASE")
        params.append(f"%{normalized_search}%")
    cursor.execute(
        f"""
        SELECT
            voucher_no,
            date,
            note,
            silver_rate,
            total_gross,
            total_net,
            total_fine,
            total_wage,
            last_balance_silver,
            last_balance_amount
        FROM estimates
        WHERE {" AND ".join(conditions)}
        ORDER BY COALESCE(voucher_no_int, -1) DESC, voucher_no DESC
        """,  # noqa: S608
        params,
    )
    return [dict(row) for row in cursor.fetchall()]


class EstimatesRepository:
    """Encapsulate estimate header/item persistence logic."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager
        self._logger = getattr(db_manager, "logger", logging.getLogger(__name__))

    def generate_voucher_no(self) -> str:
        with storage_errors(self._logger, "Could not find the next voucher number"):
            _, cursor = open_connection(self._db)
            cursor.execute("SELECT MAX(voucher_no_int) FROM estimates")
            highest = cursor.fetchone()[0]
            return "1" if highest is None else str(int(highest) + 1)

    def get_estimate_by_voucher(self, voucher_no: str) -> dict[str, Any] | None:
        """Return a saved estimate, or None when there is none with this number."""
        with (
            storage_errors(self._logger, f"Could not read estimate '{voucher_no}'"),
            read_transaction(self._db) as cursor,
        ):
            cursor.execute(
                "SELECT * FROM estimates WHERE voucher_no = ?", (voucher_no,)
            )
            estimate = cursor.fetchone()
            if estimate is None:
                return None
            cursor.execute(
                "SELECT ei.* "
                "FROM estimate_items ei "
                "WHERE ei.voucher_no = ? "
                "ORDER BY ei.is_return, ei.is_silver_bar, ei.id",
                (voucher_no,),
            )
            return {
                "header": dict(estimate),
                "items": [self._snapshot_item(item) for item in cursor.fetchall()],
            }

    def get_first_estimate_date(self) -> str | None:
        """Return the earliest estimate date (yyyy-MM-dd), None without estimates."""
        with storage_errors(self._logger, "Could not read the first estimate date"):
            _, cursor = open_connection(self._db)
            cursor.execute("SELECT MIN(date) FROM estimates")
            first_date = cursor.fetchone()[0]
            return str(first_date) if first_date else None

    def save_estimate_atomic(
        self,
        voucher_no: str,
        date: str,
        silver_rate: float,
        regular_items: Iterable[dict],
        return_items: Iterable[dict],
        totals: dict,
        *,
        original_voucher_no: str | None = None,
        draft_token: str | None = None,
    ) -> EstimateSaveResult:
        """Save one estimate, its lines and its silver bars together.

        ``original_voucher_no`` is the number the estimate was opened under, or
        None for a new one. A new estimate never replaces a saved one, and an
        opened estimate given another number moves there with its bars.
        """
        regular_items_list = [dict(item) for item in regular_items or []]
        return_items_list = [dict(item) for item in return_items or []]
        with (
            storage_errors(self._logger, f"Could not save estimate '{voucher_no}'"),
            self._explained_integrity_errors(
                voucher_no, regular_items_list + return_items_list
            ),
            write_transaction(self._db) as cursor,
        ):
            self._claim_voucher(cursor, voucher_no, original_voucher_no)

            note = totals.get("note", "")
            last_balance_silver = totals.get("last_balance_silver", 0.0)
            last_balance_amount = totals.get("last_balance_amount", 0.0)
            voucher_no_int = self._voucher_to_int(voucher_no)

            all_items = regular_items_list + return_items_list
            missing_code_keys = self._prepare_snapshots(cursor, voucher_no, all_items)
            validate_estimate(
                voucher_no,
                silver_rate,
                all_items,
                totals,
                missing_code_keys=missing_code_keys,
            )

            inventory_plan = self._prepare_inventory(
                cursor, voucher_no, regular_items_list, return_items_list
            )

            if original_voucher_no is not None:
                cursor.execute(
                    """
                    UPDATE estimates
                    SET date = ?, silver_rate = ?, total_gross = ?, total_net = ?,
                        total_fine = ?, total_wage = ?, note = ?,
                        last_balance_silver = ?, last_balance_amount = ?,
                        voucher_no_int = ?
                    WHERE voucher_no = ?
                    """,
                    (
                        date,
                        silver_rate,
                        totals.get("total_gross", 0.0),
                        totals.get("total_net", 0.0),
                        totals.get("net_fine", 0.0),
                        totals.get("net_wage", 0.0),
                        note,
                        last_balance_silver,
                        last_balance_amount,
                        voucher_no_int,
                        voucher_no,
                    ),
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO estimates
                    (voucher_no, voucher_no_int, date, silver_rate, total_gross, total_net, total_fine, total_wage, note,
                     last_balance_silver, last_balance_amount)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        voucher_no,
                        voucher_no_int,
                        date,
                        silver_rate,
                        totals.get("total_gross", 0.0),
                        totals.get("total_net", 0.0),
                        totals.get("net_fine", 0.0),
                        totals.get("net_wage", 0.0),
                        note,
                        last_balance_silver,
                        last_balance_amount,
                    ),
                )

            cursor.execute(
                "DELETE FROM estimate_items WHERE voucher_no = ?", (voucher_no,)
            )
            params = [
                (
                    voucher_no,
                    item.get("_catalog_code"),
                    item.get("name", ""),
                    float(item.get("gross", 0.0)),
                    float(item.get("poly", 0.0)),
                    float(item.get("net_wt", 0.0)),
                    float(item.get("purity", 0.0)),
                    float(item.get("wage_rate", 0.0)),
                    int(item.get("pieces", 1)),
                    str(item.get("wage_type", "WT") or "WT"),
                    float(item.get("wage", 0.0)),
                    float(item.get("fine", 0.0)),
                    0,
                    0,
                    str(item.get("line_key", "") or ""),
                    item.get("code") or None,
                    item.get("tunch"),
                )
                for item in regular_items_list
            ]
            params.extend(
                (
                    voucher_no,
                    item.get("_catalog_code"),
                    item.get("name", ""),
                    float(item.get("gross", 0.0)),
                    float(item.get("poly", 0.0)),
                    float(item.get("net_wt", 0.0)),
                    float(item.get("purity", 0.0)),
                    float(item.get("wage_rate", 0.0)),
                    int(item.get("pieces", 1)),
                    str(item.get("wage_type", "WT") or "WT"),
                    float(item.get("wage", 0.0)),
                    float(item.get("fine", 0.0)),
                    1 if item.get("is_return", False) else 0,
                    1 if item.get("is_silver_bar", False) else 0,
                    str(item.get("line_key", "") or ""),
                    item.get("code") or None,
                    item.get("tunch"),
                )
                for item in return_items_list
            )
            if params:
                cursor.executemany(
                    "INSERT INTO estimate_items (voucher_no, item_code, item_name, gross, poly, net_wt, purity, wage_rate, pieces, wage_type, wage, fine, is_return, is_silver_bar, line_key, item_code_snapshot, tunch) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    params,
                )

            result = SilverBarSynchronizationRepository.apply(
                cursor, voucher_no, inventory_plan
            )
            if draft_token is not None:
                cursor.execute(
                    "DELETE FROM estimate_draft WHERE token = ?", (draft_token,)
                )
        self._logger.info(
            "Saved estimate %s (%s): %s lines; bars +%s ~%s -%s",
            voucher_no,
            "new"
            if original_voucher_no is None
            else "updated"
            if original_voucher_no == voucher_no
            else f"moved from {original_voucher_no}",
            len(params),
            result.bars_added,
            result.bars_updated,
            result.bars_removed,
        )
        return result

    def estimate_exists(self, voucher_no: str) -> bool:
        """Say whether a saved estimate has this number; database errors raise."""
        with storage_errors(
            self._logger, f"Could not look for estimate '{voucher_no}'"
        ):
            _, cursor = open_connection(self._db)
            cursor.execute(
                "SELECT 1 FROM estimates WHERE voucher_no = ?", (voucher_no,)
            )
            return cursor.fetchone() is not None

    def _claim_voucher(self, cursor, voucher_no: str, original: str | None) -> None:
        """Check the number under the write lock, moving the estimate if it changed."""
        if original is not None and not self.estimate_exists(original):
            raise ValueError(f"Estimate {original} no longer exists.")
        if voucher_no == original:
            return
        if self.estimate_exists(voucher_no):
            raise ValueError(
                f"Estimate {voucher_no} already exists. Nothing was replaced."
            )
        if original is None:
            return
        # The three updates agree again before commit, when the links are checked.
        cursor.execute("PRAGMA defer_foreign_keys = ON")
        for table, column in (
            ("estimates", "voucher_no"),
            ("estimate_items", "voucher_no"),
            ("silver_bars", "estimate_voucher_no"),
        ):
            cursor.execute(
                f"UPDATE {table} SET {column} = ? WHERE {column} = ?",  # noqa: S608
                (voucher_no, original),
            )

    @staticmethod
    def _snapshot_item(row) -> dict:
        item = dict(row)
        item["item_code"] = (
            item.get("item_code_snapshot")
            if item.get("item_code_snapshot") is not None
            else item.get("item_code")
        )
        return item

    def _prepare_snapshots(
        self, cursor, voucher_no: str, items: list[dict]
    ) -> set[str]:
        """Resolve new catalog links while retaining same-line historical metadata."""
        from uuid import uuid4

        cursor.execute(
            "SELECT * FROM estimate_items WHERE voucher_no = ?", (voucher_no,)
        )
        existing: dict[str, dict] = {}
        for row in cursor.fetchall():
            key = str(row["line_key"] or "").strip()
            if key:
                if key in existing:
                    raise ValueError("Saved estimate contains duplicate line keys.")
                existing[key] = dict(row)
        codes = sorted(
            {str(item.get("code") or "").strip().upper() for item in items} - {""}
        )
        catalog: dict[str, dict] = {}
        for start in range(0, len(codes), 900):
            chunk = codes[start : start + 900]
            placeholders = ",".join("?" for _ in chunk)
            cursor.execute(
                f"SELECT code, tunch FROM items WHERE UPPER(code) IN ({placeholders})",  # noqa: S608
                chunk,
            )
            catalog.update(
                {str(row["code"]).upper(): dict(row) for row in cursor.fetchall()}
            )
        missing = []
        missing_code_keys = set()
        for item in items:
            code = str(item.get("code") or "").strip()
            key = str(item.get("line_key") or "").strip()
            previous = existing.get(key)
            same_line = (
                previous is not None
                and str(previous["item_code_snapshot"] or "").upper() == code.upper()
            )
            master = catalog.get(code.upper())
            if not master and not same_line:
                if code:
                    missing.append(code)
                else:
                    raise ValueError("Item code is required for new lines.")
            item["_catalog_code"] = master["code"] if master else None
            item["tunch"] = (
                previous["tunch"]
                if same_line and previous is not None
                else (master or {}).get("tunch")
            )
            if same_line and not code:
                missing_code_keys.add(key)
            # Bar keys are assigned by inventory reconciliation to preserve legacy identity.
            if not key and not item.get("is_silver_bar"):
                item["line_key"] = uuid4().hex
        if missing:
            raise ValueError(self._format_missing_code_message(missing, items))
        return missing_code_keys

    def _prepare_inventory(
        self,
        cursor: sqlite3.Cursor,
        voucher_no: str,
        regular_items: list[dict],
        return_items: list[dict],
    ) -> BarReconciliationPlan:
        bars = [
            item
            for item in return_items
            if item.get("is_silver_bar") and not item.get("is_return")
        ]
        plan = SilverBarSynchronizationRepository(self._db).prepare(
            cursor, voucher_no, bars
        )
        line_keys = []
        for item in regular_items + return_items:
            item["line_key"] = str(item.get("line_key") or "").strip()
            if item["line_key"]:
                line_keys.append(item["line_key"])
        if len(line_keys) != len(set(line_keys)):
            raise ValueError("Estimate contains duplicate line keys.")
        return plan

    @staticmethod
    def _voucher_to_int(voucher_no: str) -> Optional[int]:
        raw = str(voucher_no or "").strip()
        if not raw.isdigit():
            return None
        try:
            value = int(raw)
            return value if value <= SQLITE_MAX_INTEGER else None
        except TypeError, ValueError:
            return None

    def preview_voucher_deletion(
        self, criteria: VoucherDeletionRange
    ) -> VoucherDeletionPreview:
        with storage_errors(self._logger):
            return VoucherDeletionRepository(self._db).preview(criteria)

    def delete_voucher_range(
        self, preview: VoucherDeletionPreview
    ) -> VoucherDeletionResult:
        with storage_errors(self._logger):
            return VoucherDeletionRepository(self._db).delete(preview)

    def delete_all_estimates(self) -> None:
        with (
            storage_errors(self._logger, "Could not delete the estimates"),
            write_transaction(self._db) as cursor,
        ):
            cursor.execute("DELETE FROM estimate_items")
            cursor.execute("DELETE FROM estimate_draft")
            cursor.execute("DELETE FROM kept_drafts")
            cursor.execute("DELETE FROM estimates")

    def delete_single_estimate(self, voucher_no: str) -> None:
        """Delete an estimate and its bars, unless a bar is in a list or was issued."""
        with (
            storage_errors(self._logger, f"Could not delete estimate '{voucher_no}'"),
            write_transaction(self._db) as cursor,
        ):
            cursor.execute(
                f"""
                SELECT 1 FROM silver_bars AS bars
                WHERE bars.estimate_voucher_no = ?
                  AND {PROTECTED_BAR_SQL}
                LIMIT 1
                """,  # noqa: S608 - fixed shared protection predicate
                (voucher_no,),
            )
            if cursor.fetchone():
                raise RefusedError(
                    f"Estimate '{voucher_no}' cannot be deleted because its silver bars "
                    "are in a list or have been issued. "
                    "Keep this estimate to preserve the inventory records."
                )
            cursor.execute(
                "DELETE FROM silver_bars WHERE estimate_voucher_no = ?", (voucher_no,)
            )
            bars = cursor.rowcount
            cursor.execute(
                "DELETE FROM estimate_items WHERE voucher_no = ?", (voucher_no,)
            )
            items = cursor.rowcount
            cursor.execute("DELETE FROM estimates WHERE voucher_no = ?", (voucher_no,))
            if cursor.rowcount < 1:
                raise RefusedError(f"Estimate '{voucher_no}' was not found.")
        self._logger.info(
            "Deleted estimate %s with %s items and %s silver bars.",
            voucher_no,
            items,
            bars,
        )

    def _find_missing_item_codes(self, items: Iterable[dict]) -> List[str]:
        codes = []
        for item in items:
            code = (item.get("code") or "").strip()
            if code:
                codes.append(code)
        if not codes:
            return []
        unique_codes = list(dict.fromkeys(codes))
        if not unique_codes:
            return []

        normalized_map = {code: code.upper() for code in unique_codes}
        placeholders = ",".join("?" for _ in unique_codes)
        try:
            _, cursor = open_connection(self._db)
            # Placeholder count is generated locally; values remain parameterized.
            cursor.execute(
                f"SELECT code FROM items WHERE UPPER(code) IN ({placeholders})",  # noqa: S608
                [normalized_map[code] for code in unique_codes],
            )
            rows = cursor.fetchall()
            found = {(row["code"] or "").upper() for row in rows}
        except sqlite3.Error as exc:
            self._logger.error(
                "Failed to verify item codes before saving estimate: %s",
                exc,
                exc_info=True,
            )
            return []
        return [code for code in unique_codes if normalized_map[code] not in found]

    def _collect_item_rows(self, items: Iterable[dict]) -> dict[str, int]:
        row_map: dict[str, int] = {}
        for item in items:
            code = (item.get("code") or "").strip()
            if not code or code in row_map:
                continue
            row_number = (
                item.get("row_number") or item.get("row_index") or item.get("row")
            )
            if row_number is None:
                continue
            try:
                row_map[code] = int(row_number)
            except TypeError, ValueError:
                try:
                    row_map[code] = int(float(row_number))
                except TypeError, ValueError:
                    continue
        return row_map

    def _format_missing_code_message(
        self, missing_codes: List[str], items: Iterable[dict]
    ) -> str:
        code_to_row = self._collect_item_rows(items)
        details: List[str] = []
        for code in missing_codes:
            row_number = code_to_row.get(code)
            if row_number is not None:
                details.append(f"'{code}' (row {row_number})")
            else:
                details.append(f"'{code}'")
        if len(details) == 1:
            return (
                f"Item code {details[0]} is not defined in the item master. "
                "Please add or correct it before saving."
            )
        joined = ", ".join(details)
        return (
            f"Item codes {joined} are not defined in the item master. "
            "Please add or correct them before saving."
        )

    @contextmanager
    def _explained_integrity_errors(
        self, voucher_no: str, items: list[dict]
    ) -> Iterator[None]:
        """Name the item codes behind a refused save where that is the reason."""
        try:
            yield
        except sqlite3.IntegrityError as exc:
            raise StorageError(
                self._diagnose_integrity_error(exc, items)
                or f"Database integrity error while saving estimate '{voucher_no}': {exc}"
            ) from exc

    def _diagnose_integrity_error(
        self, exc: sqlite3.IntegrityError, items: Iterable[dict]
    ) -> str | None:
        message = str(exc)
        if "FOREIGN KEY constraint failed" in message:
            missing_codes = self._find_missing_item_codes(items)
            if missing_codes:
                return self._format_missing_code_message(missing_codes, items)
            return (
                "Foreign key constraint failed while saving estimate items. "
                "Please verify all item codes exist in the item master."
            )
        return None

    # ------------------------------------------------------------------
