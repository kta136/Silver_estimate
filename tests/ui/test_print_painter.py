"""How reports land on paper: checked in the PDF files the painter writes."""

from copy import deepcopy

import pytest
from PySide6.QtGui import QFont, QPageLayout

from silverestimate.ui.print_painter import (
    PrintLayoutError,
    _paginate,
    _Style,
    paint_report,
)
from silverestimate.ui.print_report import bar_list_report, estimate_report
from tests.factories import multi_section_print_estimate
from tests.print_support import (
    MILLIMETER,
    ensure_print_fonts,
    page_layout,
    pdf_printer,
    print_report,
    summary_of,
)


def _long_estimate(count: int):
    data = multi_section_print_estimate()
    data["items"] = [
        dict(data["items"][0], item_name=f"Long Regular Item {number:03d}")
        for number in range(1, count + 1)
    ]
    return data


def _bar_list(count: int, note: str = ""):
    return bar_list_report(
        {"list_identifier": "LIST-001", "list_note": note},
        [
            {"weight": 100 + number, "purity": 99.5, "fine_weight": 99.5 + number}
            for number in range(1, count + 1)
        ],
    )


def test_an_estimate_prints_every_part(qt_app, tmp_path):
    report = estimate_report(multi_section_print_estimate())

    pages = print_report(tmp_path / "slip.pdf", report, font=("Courier New", 7))
    text = "\n".join(page.text for page in pages)

    for part in (
        "ESTIMATE SLIP",
        "Voucher: EST-PARITY-001",
        "Silver Rate: 101.25",
        "Note: Parity fixture",
        "RETURN SILVER BARS",
        "Gross (g)",
        "Lbr Amt",
        "FINAL SILVER & AMOUNT",
        "GRAND TOTAL",
    ):
        assert part in text
    assert "Page " not in text


def test_a_long_estimate_repeats_its_headings_and_ends_with_rows(qt_app, tmp_path):
    report = estimate_report(_long_estimate(60))

    printed = print_report(tmp_path / "long.pdf", report)
    pages = [page.text for page in printed]

    assert len(pages) >= 2
    assert printed[0].width > printed[0].height
    assert all("Voucher: EST-PARITY-001" in page for page in pages)
    assert all("Item Name" in page for page in pages)
    assert "REGULAR GOODS (continued)" not in pages[0]
    assert all("REGULAR GOODS (continued)" in page for page in pages[1:])
    assert "Long Regular Item 060" in pages[-1]
    assert "SUBTOTAL" in pages[-1]
    assert "GRAND TOTAL" in pages[-1]


def test_a_long_bar_list_repeats_its_headings_and_ends_with_its_total(qt_app, tmp_path):
    pages = [
        page.text
        for page in print_report(
            tmp_path / "bars.pdf",
            _bar_list(150, "Long list"),
            page_layout(orientation="Portrait"),
            font=("Arial", 10),
        )
    ]

    assert len(pages) >= 2
    for part in ("SILVER BAR LIST DETAILS", "List ID: LIST-001", "Fine Wt (g)"):
        assert all(part in page for page in pages)
    assert all("SILVER BARS (continued)" in page for page in pages[1:])
    assert all("TOTAL (150)" not in page for page in pages[:-1])
    assert "250.00" in pages[-1]
    assert "TOTAL (150)" in pages[-1]


def test_an_empty_bar_list_prints_on_a_small_slip(qt_app, tmp_path):
    pages = print_report(
        tmp_path / "empty.pdf",
        _bar_list(0),
        page_layout((120, 190), "Portrait", (6, 6, 6, 6)),
        font=("Arial", 11),
    )

    assert len(pages) == 1
    for part in ("LIST-001", "Note: N/A", "-- No bars assigned --", "TOTAL (0)"):
        assert part in pages[0].text


def test_a_long_item_name_is_cut_and_the_table_stays_inside_the_page(qt_app, tmp_path):
    data = multi_section_print_estimate()
    name = "Very long item name " + "with extra detail " * 20
    data["items"][0]["item_name"] = name

    page = print_report(tmp_path / "name.pdf", estimate_report(data))[0]

    assert "Very long item name" in page.text
    assert name not in page.text
    right = page_layout().paintRect(QPageLayout.Unit.Point).right()
    assert 0 < page.text_right <= right + 0.5


def test_a_large_font_in_portrait_keeps_every_heading_whole(qt_app, tmp_path):
    printed = print_report(
        tmp_path / "portrait.pdf",
        estimate_report(multi_section_print_estimate()),
        page_layout(orientation="Portrait"),
        font=("Arial", 11),
    )

    assert printed[0].height > printed[0].width
    for heading in ("Gross (g)", "Poly (g)", "Net Wt (g)", "Fine Wt (g)", "Purity (%)"):
        assert heading in printed[0].text
    assert "GRAND TOTAL" in printed[-1].text


def test_a_custom_paper_size_is_used(qt_app, tmp_path):
    printed = print_report(
        tmp_path / "slip.pdf",
        estimate_report(multi_section_print_estimate()),
        page_layout((120, 190), "Portrait", (6, 6, 6, 6)),
        font=("Arial", 7),
    )

    assert 335.0 < printed[0].width < 345.0
    assert 535.0 < printed[0].height < 545.0
    assert "GRAND TOTAL" in printed[-1].text


def test_a_column_shows_the_same_decimals_on_every_page(qt_app, tmp_path):
    data = multi_section_print_estimate()
    data["items"] = [
        *[dict(data["items"][0], item_name="WholeRow", gross=10, poly=0)] * 180,
        dict(data["items"][0], item_name="FractionRow", gross=10.25),
    ]

    pages = [
        page.text
        for page in print_report(
            tmp_path / "decimals.pdf", estimate_report(data), page_layout("A5")
        )
    ]

    assert "WholeRow" in pages[0] and "FractionRow" not in pages[0]
    assert "10.00" in pages[0]
    assert any("FractionRow" in page and "10.25" in page for page in pages[1:])


@pytest.mark.parametrize("paper", ["A4", "A5", "Letter", "Legal", (150, 230)], ids=str)
@pytest.mark.parametrize("orientation", ["Portrait", "Landscape"])
@pytest.mark.parametrize("rate", [0, 75000])
def test_every_paper_prints_all_subtotals_and_one_summary(
    qt_app, tmp_path, paper, orientation, rate
):
    data = multi_section_print_estimate()
    data["header"].update(silver_rate=rate, date="2026-09-06")
    name = "Silver chain with a long descriptive catalog name " * 4
    data["items"] += [dict(data["items"][0], item_name=name) for _ in range(120)]
    for item in data["items"]:
        item["tunch"] = "92.5 + loss"
        if rate == 0:
            item["wage"] = 0
    if rate == 0:
        data["header"]["last_balance_amount"] = 0
    report = estimate_report(data, show_tunch=True)

    pages = [
        page.text
        for page in print_report(
            tmp_path / "paper.pdf", report, page_layout(paper, orientation, (5,) * 4)
        )
    ]
    text = "\n".join(pages)

    assert len(pages) > 1
    assert text.count("SUBTOTAL") == 4
    assert "2026-09-06" not in text
    assert "Tunch" in text and "(continued)" in text
    for part in ("Last balance included:", "Total Fine Weight", "Total Lbr Amt"):
        assert text.count(part) == 1
        assert part in pages[-1]
    if rate:
        assert text.count("GRAND TOTAL") == 1
        assert "GRAND TOTAL" in pages[-1]
    else:
        assert "GRAND TOTAL" not in text and "Silver Value" not in text
        assert summary_of(report)["Total Lbr Amt (₹)"] == "0"


@pytest.mark.parametrize("show_tunch", [False, True])
def test_item_codes_are_never_printed(qt_app, tmp_path, show_tunch):
    data = multi_section_print_estimate()
    for index, item in enumerate(data["items"]):
        item["item_code"] = f"PRIVATE-CODE-{index:03d}"
        item["tunch"] = "92.5"
    data["items"][1]["item_name"] = ""

    pages = print_report(
        tmp_path / "codes.pdf", estimate_report(data, show_tunch=show_tunch)
    )
    text = "\n".join(page.text for page in pages)

    assert "Code" not in text and "PRIVATE-CODE" not in text
    assert "Lbr" in text and "Wage" not in text
    assert ("Tunch" in text) is show_tunch


def test_a_section_says_continued_only_after_an_earlier_page_showed_it(qt_app):
    data = deepcopy(multi_section_print_estimate())
    data["items"][:1] = [data["items"][0]] * 12
    report = estimate_report(data)
    printer = pdf_printer("unused.pdf")
    style = _Style(QFont("Arial", 8), printer, printer.resolution())
    moved_whole = 0

    # Every page height from about a dozen rows to the whole estimate.
    for step in range(120):
        pages = _paginate(report, style, style.row_height * (14 + step * 0.25))
        seen = set()
        for page in pages:
            for part in page.parts:
                title = part.section.title
                assert part.continued is (title in seen), (step, title)
                seen.add(title)
        last = pages[-1].parts
        moved_whole += len(pages) > 1 and len(last) == 1 and not last[0].continued

    assert moved_whole, "no height moved a whole section beside the summary"


def test_every_row_is_printed_once_and_no_page_is_overfull(qt_app):
    printer = pdf_printer("unused.pdf")
    style = _Style(QFont("Arial", 8), printer, printer.resolution())
    page_height = style.row_height * 20
    header = (
        style.title_height + style.info_height + style.note_height + style.header_gap
    )

    # So many lengths that every way of ending a page comes up.
    for count in range(1, 60):
        data = _long_estimate(count)
        data["items"] += multi_section_print_estimate()["items"][2:]
        report = estimate_report(data)

        pages = _paginate(report, style, page_height)

        printed = {section.title: [] for section in report.sections}
        for page in pages:
            height = header + sum(
                style.table_top
                + len(part.rows) * style.row_height
                + (style.total_height if part.total else 0)
                for part in page.parts
            )
            height += style.section_gap * (len(page.parts) - 1)
            if page.summary:
                height += style.section_gap + style.summary_height(report)
            assert height <= page_height + 0.01, count
            for part in page.parts:
                # A heading or total without a row would stand alone.
                assert part.rows, count
                printed[part.section.title] += part.rows
        assert [tuple(rows) for rows in printed.values()] == [
            section.rows for section in report.sections
        ]
        parts = [part for page in pages for part in page.parts]
        assert sum(part.total for part in parts) == len(report.sections)
        assert [page.summary for page in pages] == [False] * (len(pages) - 1) + [True]
        assert pages[-1].parts


@pytest.mark.parametrize("kind", ["estimate", "bar list"])
def test_painting_leaves_the_margins_of_the_printer_alone(qt_app, tmp_path, kind):
    # A bar list prints into the bottom margin, which must not stay open.
    ensure_print_fonts()
    printer = pdf_printer(
        tmp_path / "margins.pdf", page_layout(margins=(10, 11, 12, 13))
    )
    report = (
        estimate_report(multi_section_print_estimate())
        if kind == "estimate"
        else _bar_list(3)
    )

    paint_report(printer, report, QFont("Arial", 8))

    margins = printer.pageLayout().margins(MILLIMETER)
    assert [
        round(side, 2)
        for side in (margins.left(), margins.top(), margins.right(), margins.bottom())
    ] == [10, 11, 12, 13]


@pytest.mark.parametrize("kind", ["estimate", "bar list"])
def test_a_report_that_does_not_fit_starts_no_print(qt_app, tmp_path, kind):
    ensure_print_fonts()
    path = tmp_path / "refused.pdf"
    printer = pdf_printer(path, page_layout(margins=(10, 11, 12, 13)))
    report = (
        estimate_report(multi_section_print_estimate())
        if kind == "estimate"
        else _bar_list(3)
    )

    with pytest.raises(PrintLayoutError, match="too small") as refusal:
        paint_report(printer, report, QFont("Arial", 90))

    assert "smaller print font" in str(refusal.value)
    assert not path.exists()
    assert round(printer.pageLayout().margins(MILLIMETER).bottom(), 2) == 13
