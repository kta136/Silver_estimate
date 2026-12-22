"""Presenter for the estimate entry experience."""

from __future__ import annotations

from collections.abc import Mapping as MappingABC
from typing import TYPE_CHECKING, Dict, Iterable, Mapping, Optional, Protocol, Sequence

from silverestimate.domain.estimate_entry import (
    LoadedEstimate as LoadedEstimate,
)
from silverestimate.domain.estimate_entry import (
    SaveItem as SaveItem,
)
from silverestimate.domain.estimate_entry import (
    SaveOutcome as SaveOutcome,
)
from silverestimate.domain.estimate_entry import (
    SavePayload as SavePayload,
)

if TYPE_CHECKING:
    from silverestimate.persistence.database_manager import DatabaseManager


class EstimateEntryView(Protocol):
    """Interface implemented by the Qt widget so the presenter can talk to it."""

    def set_voucher_number(self, voucher_no: str) -> None:
        """Display a voucher number in the UI."""

    def show_status(
        self, message: str, timeout: int = 3000, level: str = "info"
    ) -> None:
        """Note routine progress; show warnings and errors to the user."""

    def populate_row(self, row_index: int, item_data: Mapping[str, object]) -> None:
        """Fill the specified row with item data."""

    def prompt_item_selection(self, code: str) -> Optional[Mapping[str, object]]:
        """Open the item selection dialog and return chosen item data."""

    def open_history_dialog(self) -> Optional[str]:
        """Open the estimate history dialog and return selected voucher number."""

    def apply_loaded_estimate(self, loaded: "LoadedEstimate") -> bool:
        """Apply a loaded estimate to the view."""


class EstimateEntryPresenter:
    """Orchestrates estimate-entry workflows independent of the Qt widget."""

    def __init__(self, view: EstimateEntryView, database: DatabaseManager) -> None:
        self._view = view
        self._db = database

    def generate_voucher(self, *, silent: bool = False) -> str:
        """Take the next voucher number from the database and show it."""
        voucher_no: str = self._db.generate_voucher_no()
        self._view.set_voucher_number(voucher_no)
        if not silent:
            self._view.show_status(f"Generated new voucher: {voucher_no}", 2500)
        return voucher_no

    def estimate_exists(self, voucher_no: str) -> bool:
        return bool(self._db.estimate_exists(voucher_no))

    def next_voucher_no(self) -> str:
        """The next free number, without showing it."""
        return str(self._db.generate_voucher_no())

    def load_estimate(self, voucher_no: str) -> Optional[LoadedEstimate]:
        """Retrieve an estimate and convert it into presenter-friendly objects."""
        data = self._db.get_estimate_by_voucher(voucher_no)
        if not data:
            return None

        header = data.get("header") or {}
        raw_items = data.get("items") or []
        fallback_wage_types = self._load_wage_type_fallbacks(raw_items)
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
                    wage_type=self._resolve_loaded_wage_type(
                        raw,
                        fallback_wage_types.get(code.upper()),
                    ),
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

    def open_history(self) -> None:
        """Let the user pick a historic estimate and load it into the view."""
        try:
            voucher = self._view.open_history_dialog()
        except Exception as exc:
            self._view.show_status(
                f"Estimate History could not be opened: {exc}", 5000, "error"
            )
            return
        if not voucher:
            self._view.show_status("No estimate selected from history.", 2000)
            return

        try:
            loaded = self.load_estimate(voucher)
        except Exception as exc:
            self._view.show_status(
                f"Estimate {voucher} could not be opened: {exc}", 6000, "error"
            )
            return
        if loaded is None:
            self._view.show_status(
                f"Estimate {voucher} no longer exists.", 4000, "warning"
            )
            return

        success = self._view.apply_loaded_estimate(loaded)
        if success:
            self._view.show_status(f"Loaded estimate {voucher} from history.", 3000)
        else:
            self._view.show_status(
                f"Estimate {voucher} could not be opened.", 5000, "error"
            )

    def handle_item_code(self, row_index: int, code: str) -> bool:
        """Resolve an item code for the specified row, populating the view."""
        normalized = (code or "").strip().upper()
        if not normalized:
            self._view.show_status("Enter item code first", 1500)
            return False

        item = self._fetch_item(normalized)
        if item:
            self._view.populate_row(row_index, item)
            self._view.show_status(f"Item '{normalized}' loaded.", 2000)
            return True

        selected = self._view.prompt_item_selection(normalized)
        if selected:
            self._view.populate_row(row_index, selected)
            chosen_code = selected.get("code", normalized)
            self._view.show_status(f"Item '{chosen_code}' selected.", 2000)
            return True

        self._view.show_status(f"Item '{normalized}' not found.", 2000)
        return False

    def save_estimate(self, payload: SavePayload) -> SaveOutcome:
        """Persist the estimate and synchronize related silver bar metadata."""
        try:
            regular_dicts: list[Mapping[str, object]] = [
                self._item_to_dict(item) for item in payload.regular_items
            ]
            return_dicts: list[Mapping[str, object]] = [
                self._item_to_dict(item) for item in payload.return_items
            ]
            result = self._db.save_estimate_atomic(
                payload.voucher_no,
                payload.date,
                payload.silver_rate,
                regular_dicts,
                return_dicts,
                dict(payload.totals or {}),
                original_voucher_no=payload.original_voucher_no,
                draft_token=payload.draft_token,
            )
            if not result.success:
                return SaveOutcome(
                    success=False,
                    message=f"Failed to save estimate '{payload.voucher_no}'.",
                    error_detail=result.error_detail,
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
            message = " ".join(message_parts)

            return SaveOutcome(
                success=True,
                message=message,
                bars_added=result.bars_added,
            )
        except Exception as exc:
            return SaveOutcome(
                success=False,
                message=f"Unexpected error saving estimate '{payload.voucher_no}'.",
                error_detail=str(exc),
            )

    @staticmethod
    def _item_to_dict(item: SaveItem) -> Dict[str, object]:
        """Convert a SaveItem into repository-friendly mapping."""
        return {
            "code": item.code,
            "name": item.name,
            "gross": float(item.gross),
            "poly": float(item.poly),
            "net_wt": float(item.net_wt),
            "purity": float(item.purity),
            "wage_rate": float(item.wage_rate),
            "pieces": int(item.pieces),
            "wage_type": EstimateEntryPresenter._normalize_wage_type(item.wage_type),
            "wage": float(item.wage),
            "fine": float(item.fine),
            "is_return": bool(item.is_return),
            "is_silver_bar": bool(item.is_silver_bar),
            "line_key": str(item.line_key or ""),
        }

    @staticmethod
    def _normalize_wage_type(value: object) -> str:
        return "PC" if str(value or "").strip().upper() == "PC" else "WT"

    def _load_wage_type_fallbacks(
        self, raw_items: Sequence[Mapping[str, object]]
    ) -> dict[str, str]:
        unresolved_codes = [
            code
            for raw in raw_items
            if self._raw_wage_type(raw) is None
            for code in [str(raw.get("item_code", "") or "").strip().upper()]
            if code
        ]
        if not unresolved_codes:
            return {}
        rows = self._fetch_items_by_codes(unresolved_codes)
        resolved: dict[str, str] = {}
        for code, row in dict(rows or {}).items():
            normalized_code = str(code or "").strip().upper()
            if not normalized_code:
                continue
            resolved[normalized_code] = self._normalize_wage_type(
                (row or {}).get("wage_type")
            )
        return resolved

    @classmethod
    def _resolve_loaded_wage_type(
        cls,
        raw_item: Mapping[str, object],
        fallback_wage_type: Optional[str],
    ) -> str:
        raw_wage_type = cls._raw_wage_type(raw_item)
        if raw_wage_type is not None:
            return raw_wage_type
        if fallback_wage_type is not None:
            return cls._normalize_wage_type(fallback_wage_type)
        return "WT"

    @classmethod
    def _raw_wage_type(cls, raw_item: Mapping[str, object]) -> Optional[str]:
        normalized = str((raw_item or {}).get("wage_type", "") or "").strip().upper()
        if normalized in {"PC", "WT"}:
            return cls._normalize_wage_type(normalized)
        return None

    def delete_estimate(self, voucher_no: str) -> bool:
        """Delete an estimate by voucher number."""
        try:
            return bool(self._db.delete_single_estimate(voucher_no))
        except Exception:
            return False

    def _fetch_item(self, code: str) -> Optional[Mapping[str, object]]:
        """Look up one catalog item; a failed lookup counts as not found."""
        try:
            item: Optional[Mapping[str, object]] = self._db.get_item_by_code(code)
        except Exception:
            return None
        return item

    def _fetch_items_by_codes(
        self, codes: Iterable[str]
    ) -> Mapping[str, Mapping[str, object]]:
        try:
            rows = self._db.get_items_by_codes(codes)
        except Exception:
            return {}
        return rows if isinstance(rows, MappingABC) else {}
