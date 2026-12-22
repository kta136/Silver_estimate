"""Check, save and read the estimate of the entry screen, without any window."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Dict, Iterable, List

from silverestimate.domain.estimate_entry import (
    EstimateEntryRowState,
    EstimateEntrySnapshot,
    LoadedEstimate,
    SaveItem,
    SaveOutcome,
    SavePayload,
)
from silverestimate.domain.estimate_models import EstimateLine, EstimateLineCategory
from silverestimate.domain.estimate_validation import (
    validate_estimate_item,
    validate_estimate_totals,
)
from silverestimate.persistence.errors import StorageError
from silverestimate.services.estimate_calculator import compute_totals

if TYPE_CHECKING:
    from silverestimate.persistence.database_manager import DatabaseManager


@dataclass(frozen=True)
class SavePreparation:
    """Container for save payload and any row-level validation issues."""

    payload: SavePayload
    row_errors: Dict[int, str]


class SaveValidationError(ValueError):
    """Validation failure retaining row locations for the entry screen."""

    def __init__(self, row_errors: Dict[int, str], *, action: str = "saving") -> None:
        self.row_errors = row_errors
        detail = "\n".join(f"Row {row}: {error}" for row, error in row_errors.items())
        super().__init__(f"Correct the invalid rows before {action}.\n{detail}")


class EstimateEntryPersistenceService:
    """Validate a detached entry snapshot and execute one save command."""

    def __init__(self, snapshot: EstimateEntrySnapshot) -> None:
        self._snapshot = snapshot

    # ------------------------------------------------------------------ #
    # Save helpers
    # ------------------------------------------------------------------ #
    def prepare_save_payload(
        self,
        *,
        voucher_no: str,
        date: str,
        note: str,
    ) -> SavePreparation:
        """Create a SavePayload from the detached input rows."""
        rows = self._snapshot.rows
        save_items: List[SaveItem] = []
        accepted_rows: List[EstimateEntryRowState] = []
        row_errors: Dict[int, str] = {}

        for idx, row in enumerate(rows):
            if row.is_empty() and not self._has_row_data(row):
                continue
            row_number = idx + 1
            try:
                save_item = self._row_to_save_item(row, row_number)
            except ValueError as exc:
                row_errors[row_number] = str(exc)
                continue
            save_items.append(save_item)
            accepted_rows.append(row)

        if not save_items:
            if row_errors:
                raise SaveValidationError(row_errors)
            raise ValueError("No valid items found to save.")

        if not voucher_no.strip():
            raise ValueError("Voucher number is required.")
        validate_estimate_totals(
            self._snapshot.silver_rate,
            {
                "last_balance_silver": self._snapshot.last_balance_silver,
                "last_balance_amount": self._snapshot.last_balance_amount,
            },
        )
        totals = compute_totals(
            [self._row_to_estimate_line(row) for row in accepted_rows],
            silver_rate=self._snapshot.silver_rate,
            last_balance_silver=self._snapshot.last_balance_silver,
            last_balance_amount=self._snapshot.last_balance_amount,
        )

        regular_items = tuple(
            item for item in save_items if not item.is_return and not item.is_silver_bar
        )
        return_items = tuple(
            item for item in save_items if item.is_return or item.is_silver_bar
        )

        payload = SavePayload(
            voucher_no=voucher_no,
            date=date,
            silver_rate=self._snapshot.silver_rate,
            note=note,
            last_balance_silver=self._snapshot.last_balance_silver,
            last_balance_amount=self._snapshot.last_balance_amount,
            items=tuple(save_items),
            regular_items=regular_items,
            return_items=return_items,
            totals={
                "total_gross": sum(item.gross for item in save_items),
                "total_net": sum(item.net_wt for item in save_items),
                "net_fine": totals.net_fine_core,
                "net_wage": totals.net_wage_core,
                "note": note,
                "last_balance_silver": self._snapshot.last_balance_silver,
                "last_balance_amount": self._snapshot.last_balance_amount,
            },
        )
        validate_estimate_totals(payload.silver_rate, payload.totals)

        return SavePreparation(
            payload=payload,
            row_errors=row_errors,
        )

    def execute_save(
        self,
        *,
        voucher_no: str,
        date: str,
        note: str,
        database: DatabaseManager,
        original_voucher_no: str | None = None,
        draft_token: str | None = None,
    ) -> tuple[SaveOutcome, SavePreparation]:
        """Validate the snapshot, save it once, and return what happened."""
        preparation = self.prepare_save_payload(
            voucher_no=voucher_no,
            date=date,
            note=note,
        )
        if preparation.row_errors:
            return SaveOutcome(
                success=False,
                message="Estimate was not saved. Correct the invalid rows and try again.",
                error_detail="\n".join(
                    f"Row {row}: {error}"
                    for row, error in preparation.row_errors.items()
                ),
            ), preparation
        outcome = store_estimate(
            database,
            replace(
                preparation.payload,
                original_voucher_no=original_voucher_no,
                draft_token=draft_token,
            ),
        )
        return outcome, preparation

    # ------------------------------------------------------------------ #
    # Load helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def build_row_states_from_items(
        items: Iterable[SaveItem],
    ) -> List[EstimateEntryRowState]:
        """Convert persisted SaveItem entries into view-model row states."""
        rows: List[EstimateEntryRowState] = []
        for idx, item in enumerate(items):
            category = (
                EstimateLineCategory.RETURN
                if item.is_return
                else (
                    EstimateLineCategory.SILVER_BAR
                    if item.is_silver_bar
                    else EstimateLineCategory.REGULAR
                )
            )
            rows.append(
                EstimateEntryRowState(
                    code=item.code,
                    name=item.name,
                    gross=item.gross,
                    poly=item.poly,
                    net_weight=item.net_wt,
                    purity=item.purity,
                    wage_rate=item.wage_rate,
                    pieces=item.pieces,
                    wage_type=item.wage_type,
                    wage_amount=item.wage,
                    fine_weight=item.fine,
                    category=category,
                    row_index=item.row_number if item.row_number else idx + 1,
                    line_key=str(item.line_key or ""),
                    tunch=item.tunch,
                    snapshot_version=item.snapshot_version,
                )
            )
        return rows

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def _has_row_data(row: EstimateEntryRowState) -> bool:
        return bool(
            row.name.strip()
            or row.pieces not in (0, 1)
            or any(
                (
                    row.gross,
                    row.poly,
                    row.net_weight,
                    row.purity,
                    row.wage_rate,
                    row.wage_amount,
                    row.fine_weight,
                )
            )
        )

    @staticmethod
    def _row_to_estimate_line(row: EstimateEntryRowState) -> EstimateLine:
        return row.to_estimate_line()

    @staticmethod
    def _row_to_save_item(row: EstimateEntryRowState, row_number: int) -> SaveItem:
        is_return = row.category.is_return()
        is_silver_bar = row.category.is_silver_bar()

        item = SaveItem(
            code=row.code,
            row_number=row_number,
            name=row.name,
            gross=row.gross,
            poly=row.poly,
            net_wt=row.net_weight,
            purity=row.purity,
            wage_rate=row.wage_rate,
            pieces=row.pieces,
            wage_type=row.wage_type,
            wage=row.wage_amount,
            fine=row.fine_weight,
            is_return=is_return,
            is_silver_bar=is_silver_bar,
            line_key=str(row.line_key or ""),
            tunch=row.tunch,
            snapshot_version=row.snapshot_version,
        )
        validate_estimate_item(
            asdict(item), allow_missing_code=bool(row.snapshot_version and row.line_key)
        )
        return item


def load_saved_estimate(
    database: DatabaseManager, voucher_no: str
) -> LoadedEstimate | None:
    """Read an estimate for the entry screen; None when there is no such number."""
    data = database.get_estimate_by_voucher(voucher_no)
    if not data:
        return None

    header = data.get("header") or {}
    raw_items = data.get("items") or []
    catalog_wage_types = _catalog_wage_types(database, raw_items)
    items: list[SaveItem] = []
    for idx, raw in enumerate(raw_items, start=1):
        try:
            code = str(raw.get("item_code", "") or "").strip()
            item = SaveItem(
                code=code,
                row_number=int(raw.get("id", idx) or idx),
                name=str(raw.get("item_name", "") or ""),
                gross=float(raw.get("gross", 0.0) or 0.0),
                poly=float(raw.get("poly", 0.0) or 0.0),
                net_wt=float(raw.get("net_wt", 0.0) or 0.0),
                purity=float(raw.get("purity", 0.0) or 0.0),
                wage_rate=float(raw.get("wage_rate", 0.0) or 0.0),
                pieces=int(raw.get("pieces", 1) or 0),
                wage_type=_known_wage_type(raw)
                or catalog_wage_types.get(code.upper(), "WT"),
                wage=float(raw.get("wage", 0.0) or 0.0),
                fine=float(raw.get("fine", 0.0) or 0.0),
                is_return=bool(raw.get("is_return", 0)),
                is_silver_bar=bool(raw.get("is_silver_bar", 0)),
                line_key=str(raw.get("line_key", "") or ""),
                tunch=raw.get("tunch"),
                snapshot_version=int(raw.get("snapshot_version", 0) or 0),
            )
        except (AttributeError, TypeError, ValueError) as exc:
            # Opening it without the line would drop that line at the next save.
            raise ValueError(f"Line {idx} could not be read.") from exc
        items.append(item)

    return LoadedEstimate(
        voucher_no=str(header.get("voucher_no", voucher_no) or voucher_no),
        date=str(header.get("date", "") or ""),
        silver_rate=float(header.get("silver_rate", 0.0) or 0.0),
        note=str(header.get("note", "") or ""),
        last_balance_silver=float(header.get("last_balance_silver", 0.0) or 0.0),
        last_balance_amount=float(header.get("last_balance_amount", 0.0) or 0.0),
        items=tuple(items),
    )


def _known_wage_type(row: Mapping[str, object]) -> str | None:
    wage_type = str(row.get("wage_type", "") or "").strip().upper()
    return wage_type if wage_type in {"PC", "WT"} else None


def _catalog_wage_types(
    database: DatabaseManager, raw_items: Sequence[Mapping[str, object]]
) -> dict[str, str]:
    """Wage types from the item catalog, for old lines saved without one."""
    codes = [
        code
        for raw in raw_items
        if _known_wage_type(raw) is None
        for code in [str(raw.get("item_code", "") or "").strip().upper()]
        if code
    ]
    if not codes:
        return {}
    return {
        code: _known_wage_type(item) or "WT"
        for code, item in database.get_items_by_codes(codes).items()
    }


def store_estimate(database: DatabaseManager, payload: SavePayload) -> SaveOutcome:
    """Save the estimate and its silver bars together, and say how it went."""
    try:
        result = database.save_estimate_atomic(
            payload.voucher_no,
            payload.date,
            payload.silver_rate,
            [_item_to_dict(item) for item in payload.regular_items],
            [_item_to_dict(item) for item in payload.return_items],
            dict(payload.totals or {}),
            original_voucher_no=payload.original_voucher_no,
            draft_token=payload.draft_token,
        )

        def bars(count: int, kind: str = "silver bar") -> str:
            return f"{count} {kind}" if count == 1 else f"{count} {kind}s"

        message_parts = [f"Estimate '{payload.voucher_no}' saved successfully."]
        if payload.original_voucher_no not in (None, payload.voucher_no):
            message_parts.append(f"It was {payload.original_voucher_no} before.")
        if result.bars_added:
            message_parts.append(f"{bars(result.bars_added)} created.")
        if result.bars_updated:
            message_parts.append(f"{bars(result.bars_updated)} updated.")
        if result.bars_removed:
            message_parts.append(
                f"{bars(result.bars_removed, 'unused silver bar')} removed."
            )
        return SaveOutcome(
            success=True,
            message=" ".join(message_parts),
            bars_added=result.bars_added,
        )
    except StorageError as exc:
        return SaveOutcome(
            success=False,
            message=f"Failed to save estimate '{payload.voucher_no}'.",
            error_detail=str(exc),
        )
    except Exception as exc:
        return SaveOutcome(
            success=False,
            message=f"Unexpected error saving estimate '{payload.voucher_no}'.",
            error_detail=str(exc),
        )


def _item_to_dict(item: SaveItem) -> dict[str, object]:
    return {
        "code": item.code,
        "name": item.name,
        "gross": float(item.gross),
        "poly": float(item.poly),
        "net_wt": float(item.net_wt),
        "purity": float(item.purity),
        "wage_rate": float(item.wage_rate),
        "pieces": int(item.pieces),
        "wage_type": _known_wage_type({"wage_type": item.wage_type}) or "WT",
        "wage": float(item.wage),
        "fine": float(item.fine),
        "is_return": bool(item.is_return),
        "is_silver_bar": bool(item.is_silver_bar),
        "line_key": str(item.line_key or ""),
    }
