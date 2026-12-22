"""Tests for the direct Modern estimate print layout."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PySide6.QtGui import QFont
from PySide6.QtPrintSupport import QPrinter

from silverestimate.ui import estimate_print_renderer as renderer_module
from silverestimate.ui.estimate_print_document import EstimatePrintDocument
from silverestimate.ui.estimate_print_layout import REGULAR_COLUMNS
from silverestimate.ui.estimate_print_renderer import (
    EstimatePrintRenderer,
    _section_gap_height,
)
from silverestimate.ui.modern_print_primitives import (
    build_modern_print_style,
    column_divider_positions,
)
from tests.factories import multi_section_print_estimate


def test_modern_layout_matches_semantic_golden_for_all_sections() -> None:
    renderer = EstimatePrintRenderer()
    document = EstimatePrintDocument.from_mapping(multi_section_print_estimate())
    expected = (
        (Path(__file__).parents[1] / "golden" / "modern_estimate_multi_section.txt")
        .read_text(encoding="utf-8")
        .rstrip("\n")
    )

    layout = renderer.build_modern_layout(document)

    assert layout.normalized_text() == expected
    assert "/Doz." not in layout.normalized_text()
    assert "Date:" not in layout.normalized_text()
    assert tuple(section.title for section in layout.sections) == (
        "REGULAR GOODS",
        "RETURN GOODS",
        "SILVER BARS",
        "RETURN SILVER BARS",
    )
    assert all(
        0.0 <= column.start_ratio < column.start_ratio + column.width_ratio <= 1.0
        for section in layout.sections
        for column in section.columns
    )
    assert tuple(column.key for column in layout.sections[0].columns) == (
        "sno",
        "name",
        "gross",
        "poly",
        "net",
        "purity",
        "wage_rate",
        "pieces",
        "wage",
        "fine",
    )
    regular_positions = {
        column.key: (column.start_ratio, column.width_ratio)
        for column in layout.sections[0].columns
    }
    for section in layout.sections[1:]:
        for column in section.columns:
            assert (column.start_ratio, column.width_ratio) == regular_positions[
                column.key
            ]
    assert "GOODS NOT RETURNABLE" not in layout.normalized_text()


def test_tunch_column_is_optional_and_missing_values_stay_blank() -> None:
    renderer = EstimatePrintRenderer()
    estimate_data = deepcopy(multi_section_print_estimate())
    estimate_data["items"][0]["tunch"] = "92.5 + loss"

    modern_document = EstimatePrintDocument.from_mapping(
        estimate_data,
        show_tunch=True,
    )
    modern = renderer.build_modern_layout(modern_document)
    regular = modern.sections[0]
    assert all(
        column.key != "type"
        for section in modern.sections
        for column in section.columns
    )

    assert tuple(column.key for column in regular.columns[:3]) == (
        "sno",
        "name",
        "tunch",
    )
    assert regular.rows[0].values[2] == "92.5 + loss"
    assert regular.rows[1].values[2] == ""
    assert regular.total_row.values[2] == ""


def test_zero_silver_rate_omits_cost_and_total_metrics() -> None:
    estimate_data = deepcopy(multi_section_print_estimate())
    estimate_data["header"]["silver_rate"] = 0

    layout = EstimatePrintRenderer().build_modern_layout(
        EstimatePrintDocument.from_mapping(estimate_data)
    )

    assert tuple(metric.label for metric in layout.final_metrics) == (
        "Total Fine Weight (g)",
        "Total Lbr Amt (₹)",
    )
    assert "Silver Value (₹):" not in layout.normalized_text()
    assert "GRAND TOTAL (₹):" not in layout.normalized_text()


def test_modern_tables_share_aligned_columns_and_compact_section_gaps() -> None:
    renderer = EstimatePrintRenderer()
    layout = renderer.build_modern_layout(
        EstimatePrintDocument.from_mapping(multi_section_print_estimate())
    )
    style = type("Style", (), {"section_gap": 24.0})()
    divider_positions = column_divider_positions(REGULAR_COLUMNS, 100.0)

    assert len(divider_positions) == len(REGULAR_COLUMNS) - 1
    assert all(
        a < b for a, b in zip(divider_positions, divider_positions[1:], strict=False)
    )
    assert tuple(
        _section_gap_height(section, style) for section in layout.sections
    ) == (
        6.0,
        6.0,
        6.0,
        6.0,
    )


def test_zero_wages_remains_explicit_in_summary() -> None:
    estimate_data = deepcopy(multi_section_print_estimate())
    estimate_data["header"]["last_balance_amount"] = 0
    for item in estimate_data["items"]:
        item["wage"] = 0

    layout = EstimatePrintRenderer().build_modern_layout(
        EstimatePrintDocument.from_mapping(estimate_data)
    )

    assert tuple(metric.label for metric in layout.final_metrics) == (
        "Total Fine Weight (g)",
        "Total Lbr Amt (₹)",
        "Silver Value (₹)",
        "GRAND TOTAL (₹)",
    )
    assert layout.final_metrics[1].value == "0"


def test_summary_footer_uses_full_width_four_metric_block(monkeypatch) -> None:
    estimate_data = deepcopy(multi_section_print_estimate())
    estimate_data["header"].update(
        last_balance_silver=0,
        last_balance_amount=0,
    )
    layout = EstimatePrintRenderer().build_modern_layout(
        EstimatePrintDocument.from_mapping(estimate_data)
    )
    text_calls = []
    block_calls = []

    monkeypatch.setattr(
        renderer_module,
        "_draw_text",
        lambda _painter, rect, text, **_kwargs: text_calls.append((rect, text)),
    )

    def record_metric_block(
        _painter,
        title,
        metrics,
        _style,
        *,
        page_width,
        y,
        dark_title,
    ):
        block_calls.append((title, metrics, page_width, y, dark_title))
        return y + 1

    monkeypatch.setattr(renderer_module, "_draw_metric_block", record_metric_block)
    style = type(
        "Style",
        (),
        {
            "metadata_height": 8.0,
            "summary_gap": 4.0,
            "base_font": None,
            "base_metrics": None,
            "padding": 0.0,
        },
    )()

    renderer_module._draw_summary(
        None,
        layout,
        style,
        page_width=300.0,
        y=20.0,
    )

    assert text_calls == []
    title, metrics, page_width, y, dark_title = block_calls[0]
    assert title == "FINAL SILVER & AMOUNT"
    assert tuple(metric.label for metric in metrics) == (
        "Total Fine Weight (g)",
        "Total Lbr Amt (₹)",
        "Silver Value (₹)",
        "GRAND TOTAL (₹)",
    )
    assert page_width == 300.0
    assert y == 24.0
    assert dark_title is True


def test_grand_total_rounds_like_the_estimate_screen() -> None:
    # A historical wage just under the half paisa. Adding the carried amount to
    # it as a float gave 5000.495, printed as 5,001; the screen shows 5,000.49.
    estimate_data = deepcopy(multi_section_print_estimate())
    estimate_data["header"].update(
        silver_rate=100.0,
        last_balance_silver=0,
        last_balance_amount=5000.0,
    )
    item = estimate_data["items"][0]
    item.update(fine=0.0, wage=0.4949999999999999)
    estimate_data["items"] = [item]

    layout = EstimatePrintRenderer().build_modern_layout(
        EstimatePrintDocument.from_mapping(estimate_data)
    )

    metrics = {metric.label: metric.value for metric in layout.final_metrics}
    assert metrics["Total Lbr Amt (₹)"] == "5,000"
    assert metrics["GRAND TOTAL (₹)"] == "5,000"


def test_a_section_says_continued_only_after_an_earlier_page_showed_it(qt_app) -> None:
    del qt_app
    data = deepcopy(multi_section_print_estimate())
    data["items"][:1] = [deepcopy(data["items"][0]) for _ in range(12)]
    layout = EstimatePrintRenderer().build_modern_layout(
        EstimatePrintDocument.from_mapping(data)
    )
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    style = build_modern_print_style(QFont("Arial", 8), printer)
    row = style.row_height
    moved_whole = 0

    # Every page height from about a dozen rows to the whole estimate.
    for step in range(120):
        pages = renderer_module._paginate(layout, style, row * (14 + step * 0.25))
        seen: set[str] = set()
        for page in pages:
            for fragment in page.fragments:
                title = fragment.section.title
                assert fragment.continued is (title in seen), (step, title)
                seen.add(title)
        last = pages[-1].fragments
        moved_whole += len(pages) > 1 and len(last) == 1 and not last[0].continued

    assert moved_whole, "no height moved a whole section beside the summary"
