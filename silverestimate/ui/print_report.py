"""What the printed reports say: estimate slips and silver-bar lists.

The two builders turn an estimate or a bar list into finished text. How that
text looks on paper is the business of ``print_painter``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from silverestimate.domain.estimate_totals import calculate_grand_total
from silverestimate.domain.numeric_policy import (
    WEIGHT_PLACES,
    fixed_decimal,
    quantize,
    silver_value,
    sum_values,
)

from .estimate_table_formatting import format_indian_number

Alignment = Literal["left", "center", "right"]


@dataclass(frozen=True)
class Column:
    """One table column; ``width`` is its share beside the other columns."""

    title: str
    width: int
    alignment: Alignment = "right"
    # Long row text is cut with "…"; in other columns its font gets smaller.
    cut: bool = False


@dataclass(frozen=True)
class Section:
    """One table. A row with a single value is a message across the table."""

    title: str
    columns: tuple[Column, ...]
    rows: tuple[tuple[str, ...], ...]
    total: tuple[str, ...]


@dataclass(frozen=True)
class Metric:
    label: str
    value: str
    emphasis: bool = False


@dataclass(frozen=True)
class Report:
    kind: Literal["estimate", "bar_list"]
    title: str
    left: str
    right: str
    note: str
    sections: tuple[Section, ...]
    last_balance: str = ""
    summary: tuple[Metric, ...] = ()


@dataclass(frozen=True)
class _NumberColumn:
    title: str
    width: int
    field: str
    grouped: bool = True
    totalled: bool = True


_NUMBER_COLUMNS = (
    _NumberColumn("Gross (g)", 8, "gross"),
    _NumberColumn("Poly (g)", 7, "poly"),
    _NumberColumn("Net Wt (g)", 8, "net_wt"),
    _NumberColumn("Purity (%)", 7, "purity", grouped=False, totalled=False),
    _NumberColumn("Lbr", 8, "wage_rate", grouped=False, totalled=False),
    _NumberColumn("Pieces", 5, "pieces"),
    _NumberColumn("Lbr Amt (₹)", 10, "wage"),
    _NumberColumn("Fine Wt (g)", 8, "fine"),
)

# Printed in this order: title, return, silver bar. Only regular goods add to
# the final figures; every other section is taken off.
_SECTIONS = (
    ("REGULAR GOODS", False, False),
    ("RETURN GOODS", True, False),
    ("SILVER BARS", False, True),
    ("RETURN SILVER BARS", True, True),
)

_BAR_COLUMNS = (
    Column(" SNo ", 12, "center", cut=True),
    Column(" Weight (g) ", 30, cut=True),
    Column(" Purity (%) ", 24, cut=True),
    Column(" Fine Wt (g) ", 34, cut=True),
)


def estimate_report(data: Mapping[str, Any], *, show_tunch: bool = False) -> Report:
    """Build the slip for an estimate as saved, or as it stands on screen."""
    header = data["header"]
    items = data["items"]
    sections = []
    fine_parts = []
    wage_parts = []
    for title, is_return, is_bar in _SECTIONS:
        chosen = [
            item
            for item in items
            if bool(item.get("is_return")) == is_return
            and bool(item.get("is_silver_bar")) == is_bar
        ]
        if not chosen:
            continue
        section, fine, wage = _estimate_section(title, chosen, show_tunch=show_tunch)
        sections.append(section)
        sign = -1 if is_return or is_bar else 1
        fine_parts.append(sign * fine)
        wage_parts.append(sign * wage)

    rate = _number(header, "silver_rate")
    balance_silver = _number(header, "last_balance_silver")
    balance_amount = _number(header, "last_balance_amount")
    fine = sum_values(fine_parts)
    wage = sum_values(wage_parts)
    net_fine = sum_values((fine, balance_silver))
    summary = [
        Metric("Total Fine Weight (g)", _weight(net_fine)),
        Metric("Total Lbr Amt (₹)", _rupees(sum_values((wage, balance_amount)))),
    ]
    if rate > 0:
        # The carried balances go in separately, as on screen, so both round alike.
        grand_total = calculate_grand_total(
            net_fine=fine,
            net_wage=wage,
            silver_rate=rate,
            last_balance_silver=balance_silver,
            last_balance_amount=balance_amount,
        )
        summary += [
            Metric("Silver Value (₹)", _rupees(silver_value(net_fine, rate))),
            Metric("GRAND TOTAL (₹)", _rupees(grand_total), emphasis=True),
        ]
    last_balance = ""
    if balance_silver or balance_amount:
        last_balance = (
            f"Last balance included: Silver: {_weight(balance_silver)} g  ·  "
            f"Amount: ₹ {format_indian_number(balance_amount, 2)}"
        )
    return Report(
        kind="estimate",
        title="ESTIMATE SLIP",
        left=f"Voucher: {header['voucher_no']}",
        right=f"Silver Rate: {format_indian_number(rate, 2) if rate > 0 else '—'}",
        note=str(header.get("note") or "").strip(),
        sections=tuple(sections),
        last_balance=last_balance,
        summary=tuple(summary),
    )


def bar_list_report(
    details: Mapping[str, Any], bars: Iterable[Mapping[str, Any]]
) -> Report:
    """Build the report for one silver-bar list."""
    weights = []
    fine_weights = []
    rows: list[tuple[str, ...]] = []
    for number, bar in enumerate(bars, start=1):
        weights.append(_number(bar, "weight"))
        fine_weights.append(_number(bar, "fine_weight"))
        purity = format_indian_number(_number(bar, "purity"), 2)
        rows.append(
            (str(number), _weight(weights[-1]), purity, _weight(fine_weights[-1]))
        )
    total = (
        f"TOTAL ({len(rows)})",
        _weight(sum_values(weights)),
        "",
        _weight(sum_values(fine_weights)),
    )
    return Report(
        kind="bar_list",
        title="SILVER BAR LIST DETAILS",
        left=f"List ID: {details['list_identifier']}",
        right="",
        note=str(details.get("list_note") or "N/A"),
        sections=(
            Section(
                "SILVER BARS",
                _BAR_COLUMNS,
                tuple(rows) or (("-- No bars assigned --",),),
                total,
            ),
        ),
    )


def _estimate_section(
    title: str, items: list[Mapping[str, Any]], *, show_tunch: bool
) -> tuple[Section, float, float]:
    """Return one section with its fine-weight and labour totals."""
    columns = [Column("#", 3, "center"), Column("Item Name", 24, "left", cut=True)]
    cells = [
        [str(number) for number in range(1, len(items) + 1)],
        [str(item.get("item_name") or "").strip() for item in items],
    ]
    total = ["", "SUBTOTAL"]
    if show_tunch:
        columns.append(Column("Tunch", 6, "left", cut=True))
        cells.append([str(item.get("tunch") or "").strip() for item in items])
        total.append("")

    totals = {}
    for column in _NUMBER_COLUMNS:
        values = [_item_number(item, column.field) for item in items]
        shown = list(values)
        if column.totalled:
            totals[column.field] = sum_values(values)
            shown.append(totals[column.field])
        # A column shows decimals only if one of its numbers has any.
        places = 0 if all(_is_whole(value) for value in shown) else 2
        write = format_indian_number if column.grouped else fixed_decimal
        columns.append(Column(column.title, column.width))
        cells.append([write(value, places) for value in values])
        total.append(write(shown[-1], places) if column.totalled else "")
    return (
        Section(title, tuple(columns), tuple(zip(*cells, strict=True)), tuple(total)),
        totals["fine"],
        totals["wage"],
    )


def _item_number(item: Mapping[str, Any], field: str) -> float:
    if field == "net_wt" and item.get(field) in (None, ""):
        return _number(item, "gross") - _number(item, "poly")
    return _number(item, field)


def _number(row: Mapping[str, Any], field: str) -> float:
    """Read a number; old records may hold nothing where there was none."""
    value = row.get(field)
    if value in (None, ""):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a number") from exc


def _is_whole(value: float) -> bool:
    rounded = quantize(value, 2)
    return rounded == rounded.to_integral_value()


def _weight(value: float) -> str:
    return format_indian_number(value, WEIGHT_PLACES)


def _rupees(value: float) -> str:
    return format_indian_number(value, 0)
