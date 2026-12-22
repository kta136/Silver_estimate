"""What estimate slips and silver-bar lists say, before anything is drawn."""

from copy import deepcopy
from pathlib import Path

import pytest

from silverestimate.ui.print_report import bar_list_report, estimate_report
from tests.factories import multi_section_print_estimate, regular_item
from tests.print_support import column_of, report_text, summary_of

GOLDEN = Path(__file__).parents[1] / "golden"


def _golden(name: str) -> str:
    return (GOLDEN / name).read_text(encoding="utf-8").rstrip("\n")


def _estimate(items, **header):
    return {"header": {"voucher_no": "V-001", **header}, "items": items}


def _named(name, **values):
    return regular_item(item_name=name, **values)


# --- Estimates -----------------------------------------------------------


def test_an_estimate_with_every_section_reads_as_agreed() -> None:
    data = multi_section_print_estimate()
    for index, item in enumerate(data["items"]):
        item["item_code"] = f"PRIVATE-CODE-{index}"

    text = report_text(estimate_report(data))

    assert text == _golden("modern_estimate_multi_section.txt")
    assert "Date:" not in text
    assert "PRIVATE-CODE" not in text


def test_every_section_has_the_same_columns() -> None:
    report = estimate_report(multi_section_print_estimate())

    assert len(report.sections) == 4
    assert len({section.columns for section in report.sections}) == 1


def test_the_tunch_column_is_optional_and_a_missing_value_stays_blank() -> None:
    data = multi_section_print_estimate()
    data["items"][0]["tunch"] = "92.5 + loss"

    regular = estimate_report(data, show_tunch=True).sections[0]

    assert [column.title for column in regular.columns[:3]] == [
        "#",
        "Item Name",
        "Tunch",
    ]
    assert column_of(regular, "Tunch") == ["92.5 + loss", "", ""]
    assert "Tunch" not in report_text(estimate_report(data))


def test_without_a_silver_rate_there_is_no_value_or_grand_total() -> None:
    data = multi_section_print_estimate()
    data["header"]["silver_rate"] = 0

    report = estimate_report(data)

    assert report.right == "Silver Rate: —"
    assert list(summary_of(report)) == ["Total Fine Weight (g)", "Total Lbr Amt (₹)"]


def test_no_labour_is_printed_as_zero() -> None:
    data = multi_section_print_estimate()
    data["header"]["last_balance_amount"] = 0
    for item in data["items"]:
        item["wage"] = 0

    assert summary_of(estimate_report(data))["Total Lbr Amt (₹)"] == "0"


def test_rows_keep_decimals_and_the_final_amounts_are_whole_rupees() -> None:
    item = _named(
        "Chain",
        gross=1.54,
        poly=0.04,
        net_wt=1.5,
        purity=92.54,
        wage_rate=10.04,
        fine=1.23,
        wage=100.24,
    )
    data = _estimate(
        [item], silver_rate=10.1, last_balance_silver=0.27, last_balance_amount=50.54
    )

    report = estimate_report(data)

    numbers = ("1.54", "0.04", "1.50", "92.54", "10.04", "1", "100.24", "1.23")
    assert report.sections[0].rows == (("1", "Chain", *numbers),)
    assert report.last_balance == (
        "Last balance included: Silver: 0.27 g  ·  Amount: ₹ 50.54"
    )
    assert summary_of(report) == {
        "Total Fine Weight (g)": "1.50",
        "Total Lbr Amt (₹)": "151",
        "Silver Value (₹)": "15",
        "GRAND TOTAL (₹)": "166",
    }


def test_purity_above_100_is_printed_as_it_is() -> None:
    item = _named("Chain", gross=10, net_wt=10, purity=125.5, fine=12.55)

    report = estimate_report(_estimate([item]))

    assert column_of(report.sections[0], "Purity (%)") == ["125.50", ""]
    assert column_of(report.sections[0], "Fine Wt (g)") == ["12.55", "12.55"]
    assert summary_of(report)["Total Fine Weight (g)"] == "12.55"


def test_grand_total_rounds_like_the_estimate_screen() -> None:
    # A historical wage just under the half paisa. Adding the carried amount to
    # it as a float gave 5000.495, printed as 5,001; the screen shows 5,000.49.
    item = _named("Chain", fine=0.0, wage=0.4949999999999999)
    data = _estimate([item], silver_rate=100.0, last_balance_amount=5000.0)

    summary = summary_of(estimate_report(data))

    assert summary["Total Lbr Amt (₹)"] == "5,000"
    assert summary["GRAND TOTAL (₹)"] == "5,000"


@pytest.mark.parametrize(
    ("field", "title"),
    [
        ("gross", "Gross (g)"),
        ("poly", "Poly (g)"),
        ("net_wt", "Net Wt (g)"),
        ("purity", "Purity (%)"),
        ("wage_rate", "Lbr"),
        ("pieces", "Pieces"),
        ("fine", "Fine Wt (g)"),
        ("wage", "Lbr Amt (₹)"),
    ],
)
@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ((10, 20), ["10", "20"]),
        ((10, 20.25), ["10.00", "20.25"]),
        ((0, 0), ["0", "0"]),
        ((-0.001, 9.999), ["0", "10"]),
        ((-1.005, 2), ["-1.01", "2.00"]),
    ],
)
def test_every_row_of_a_column_shows_the_same_decimals(field, title, values, expected):
    items = [_named("Item", **{field: value}) for value in values]

    section = estimate_report(_estimate(items)).sections[0]

    assert column_of(section, title)[:2] == expected


def test_a_subtotal_with_a_fraction_gives_its_column_decimals() -> None:
    items = [_named("First", gross=10.004), _named("Second", gross=20.004)]

    section = estimate_report(_estimate(items)).sections[0]

    assert column_of(section, "Gross (g)") == ["10.00", "20.00", "30.01"]
    assert column_of(section, "Purity (%)")[-1] == ""
    assert column_of(section, "Lbr")[-1] == ""


def test_each_section_chooses_its_own_decimals() -> None:
    items = [_named("First", gross=10), _named("Second", gross=20.25, is_return=True)]

    sections = estimate_report(_estimate(items)).sections

    assert [column_of(section, "Gross (g)")[0] for section in sections] == [
        "10",
        "20.25",
    ]


def test_old_lines_without_a_net_weight_get_it_from_gross_and_poly() -> None:
    item = _named("Chain", gross=10, poly=0.5)
    del item["net_wt"]

    section = estimate_report(_estimate([item])).sections[0]

    assert column_of(section, "Net Wt (g)") == ["9.50", "9.50"]


def test_a_number_that_cannot_be_read_is_named() -> None:
    data = deepcopy(multi_section_print_estimate())
    data["items"][0]["gross"] = "not-a-number"

    with pytest.raises(ValueError, match="gross must be a number"):
        estimate_report(data)


# --- Silver-bar lists ----------------------------------------------------


def test_a_bar_list_reads_as_agreed() -> None:
    report = bar_list_report(
        {
            "list_identifier": "LIST-<script>",
            "list_note": "<b>fragile</b>",
            "creation_date": "2026-07-01",
        },
        [
            {
                "bar_id": "<B-1>",
                "estimate_voucher_no": "V<script>",
                "weight": 12.5,
                "purity": 99.2,
                "fine_weight": 12.4,
                "date_added": "2026-07-20",
                "status": "In <Stock>",
            },
            {"weight": 7.25, "purity": 98, "fine_weight": 7.2},
        ],
    )

    assert report_text(report) == _golden("modern_silver_bar_list.txt")


def test_a_bar_list_without_a_note_or_bars_says_so() -> None:
    details = {"list_identifier": "LIST-012", "list_note": None}
    bar = {"weight": 12.5, "purity": 125.5, "fine_weight": 15.69}

    filled = bar_list_report(details, [bar])
    empty = bar_list_report(details, [])

    assert filled.note == "N/A"
    assert filled.sections[0].rows == (("1", "12.50", "125.50", "15.69"),)
    assert filled.sections[0].total == ("TOTAL (1)", "12.50", "", "15.69")
    assert empty.sections[0].rows == (("-- No bars assigned --",),)
    assert empty.sections[0].total == ("TOTAL (0)", "0.00", "", "0.00")


def test_a_bar_list_groups_large_weights_and_names_an_unreadable_one() -> None:
    details = {"list_identifier": "LIST-001"}
    bar = {"weight": 123456.789, "purity": 99.9, "fine_weight": 123333.332}

    rows = bar_list_report(details, [bar]).sections[0].rows

    assert rows == (("1", "1,23,456.79", "99.90", "1,23,333.33"),)
    with pytest.raises(ValueError, match="weight must be a number"):
        bar_list_report(details, [{"weight": "not-a-number"}])


def test_a_bar_list_adds_the_recorded_weights_exactly() -> None:
    # Plain float addition gives 317.66499999999996, which would print 317.66.
    bars = [
        {"weight": weight, "purity": 100, "fine_weight": weight}
        for weight in (84.006, 233.659)
    ]

    total = bar_list_report({"list_identifier": "LIST-001"}, bars).sections[0].total

    assert total == ("TOTAL (2)", "317.67", "", "317.67")
