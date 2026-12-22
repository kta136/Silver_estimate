from __future__ import annotations

import pytest

from silverestimate.domain.estimate_entry import (
    EstimateEntryRowState,
    EstimateEntrySnapshot,
    SaveItem,
    SavePayload,
)
from silverestimate.domain.estimate_models import EstimateLineCategory
from silverestimate.domain.estimate_save import EstimateSaveResult
from silverestimate.persistence.errors import StorageError
from silverestimate.services.estimate_entry_persistence import (
    EstimateEntryPersistenceService,
    load_saved_estimate,
    store_estimate,
)


def _row(
    code: str,
    category: EstimateLineCategory,
    *,
    gross: float,
    poly: float,
    net: float,
    fine: float,
    wage: float,
    purity: float = 0.0,
    wage_rate: float = 0.0,
    pieces: int = 1,
    wage_type: str = "WT",
) -> EstimateEntryRowState:
    return EstimateEntryRowState(
        code=code,
        name=f"{code}-name",
        gross=gross,
        poly=poly,
        net_weight=net,
        fine_weight=fine,
        wage_amount=wage,
        purity=purity,
        wage_rate=wage_rate,
        pieces=pieces,
        wage_type=wage_type,
        category=category,
    )


class _Database:
    """The estimate and item calls of the service, answered from memory."""

    def __init__(self):
        self.estimate = None
        self.items = {}
        self.item_lookups = []
        self.saves = []
        self.save_result = EstimateSaveResult()
        self.save_error = None

    def get_estimate_by_voucher(self, voucher_no):
        return self.estimate

    def get_items_by_codes(self, codes):
        self.item_lookups.append(list(codes))
        return {code: self.items[code] for code in codes if code in self.items}

    def save_estimate_atomic(
        self, voucher_no, date, silver_rate, regular, returns, totals, **identity
    ):
        self.saves.append(
            {"voucher": voucher_no, "regular": regular, "returns": returns, **identity}
        )
        if self.save_error is not None:
            raise self.save_error
        return self.save_result


def test_prepare_save_payload_aggregates_rows():
    rows = [
        _row(
            "REG001",
            EstimateLineCategory.REGULAR,
            gross=10.0,
            poly=1.0,
            net=9.0,
            fine=8.325,
            wage=90.0,
            purity=92.5,
            wage_rate=10.0,
        ),
        _row(
            "RET001",
            EstimateLineCategory.RETURN,
            gross=2.0,
            poly=0.2,
            net=1.8,
            fine=1.35,
            wage=0.0,
            purity=75.0,
        ),
        _row(
            "BAR001",
            EstimateLineCategory.SILVER_BAR,
            gross=3.0,
            poly=0.0,
            net=3.0,
            fine=2.997,
            wage=0.0,
            purity=99.9,
        ),
    ]
    totals_inputs = dict(
        silver_rate=75.0,
        last_balance_silver=0.5,
        last_balance_amount=50.0,
    )

    service = EstimateEntryPersistenceService(
        EstimateEntrySnapshot.capture(rows, **totals_inputs)
    )
    prep = service.prepare_save_payload(
        voucher_no="ABC123",
        date="2025-10-17",
        note="hello",
    )

    assert list(prep.row_errors) == []
    assert prep.row_errors == {}

    payload = prep.payload
    assert payload.voucher_no == "ABC123"
    assert payload.silver_rate == pytest.approx(75.0)
    assert len(payload.items) == 3
    assert {item.code for item in payload.regular_items} == {"REG001"}
    assert {item.code for item in payload.return_items} == {"RET001", "BAR001"}
    assert payload.regular_items[0].wage_type == "WT"
    assert payload.totals["total_gross"] == pytest.approx(15.0)
    assert payload.totals["total_net"] == pytest.approx(13.8)
    assert payload.totals["net_fine"] == pytest.approx(3.978)
    assert payload.totals["net_wage"] == pytest.approx(90.0)
    assert all(item.line_key for item in payload.items)


def test_prepare_save_payload_skips_invalid_rows():
    rows = [
        _row(
            "GOOD",
            EstimateLineCategory.REGULAR,
            gross=5.0,
            poly=0.5,
            net=4.5,
            fine=4.1625,
            wage=45.0,
            wage_rate=10.0,
            purity=92.5,
        ),
        _row(
            "BAD",
            EstimateLineCategory.RETURN,
            gross=1.0,
            poly=0.1,
            net=-0.2,
            fine=0.5,
            wage=0.0,
        ),
    ]

    service = EstimateEntryPersistenceService(
        EstimateEntrySnapshot.capture(rows, silver_rate=0.0)
    )
    prep = service.prepare_save_payload(
        voucher_no="SKIP",
        date="2025-10-17",
        note="note",
    )

    assert list(prep.row_errors) == [2]
    assert "cannot be negative" in prep.row_errors[2].lower()
    assert len(prep.payload.items) == 1
    assert prep.payload.items[0].code == "GOOD"
    assert prep.payload.totals["net_fine"] == pytest.approx(4.1625)
    database = _Database()
    outcome, _ = service.execute_save(
        voucher_no="SKIP", date="2025-10-17", note="note", database=database
    )
    assert not outcome.success
    assert "Row 2" in outcome.error_detail
    assert database.saves == []
    assert len(rows) == 2


@pytest.mark.parametrize(
    "field,value",
    [
        ("gross", float("nan")),
        ("fine_weight", float("inf")),
        ("wage_rate", float("nan")),
        ("purity", -0.01),
        ("purity", float("nan")),
        ("purity", float("inf")),
        ("pieces", 2**63),
        ("pieces", 1.5),
        ("poly", 11),
    ],
)
def test_execute_save_rejects_invalid_row_numbers(field, value):
    from dataclasses import replace

    good = _row(
        "GOOD", EstimateLineCategory.REGULAR, gross=10, poly=0, net=10, fine=9, wage=10
    )
    rows = [good, replace(good, code="BAD", **{field: value})]
    database = _Database()
    outcome, prep = EstimateEntryPersistenceService(
        EstimateEntrySnapshot.capture(rows, silver_rate=0.0)
    ).execute_save(voucher_no="1", date="2026-09-05", note="draft", database=database)
    assert not outcome.success
    assert list(prep.row_errors) == [2]
    assert "Row 2" in outcome.error_detail
    assert database.saves == []


def test_populated_row_without_code_cannot_be_silently_dropped():
    rows = [
        _row(
            "GOOD",
            EstimateLineCategory.REGULAR,
            gross=10,
            poly=0,
            net=10,
            fine=9,
            wage=10,
        ),
        EstimateEntryRowState(gross=2),
        EstimateEntryRowState(),
    ]
    database = _Database()
    outcome, prep = EstimateEntryPersistenceService(
        EstimateEntrySnapshot.capture(rows, silver_rate=0.0)
    ).execute_save(voucher_no="1", date="2026-09-05", note="", database=database)
    assert not outcome.success
    assert list(prep.row_errors) == [2]
    assert "code" in prep.row_errors[2].lower()
    assert database.saves == []


def test_prepare_save_payload_raises_when_no_valid_rows():
    rows = [
        _row(
            "NEG",
            EstimateLineCategory.REGULAR,
            gross=1.0,
            poly=0.0,
            net=-1.0,
            fine=-0.5,
            wage=-10.0,
        )
    ]

    service = EstimateEntryPersistenceService(
        EstimateEntrySnapshot.capture(rows, silver_rate=0.0)
    )

    with pytest.raises(ValueError):
        service.prepare_save_payload(
            voucher_no="FAIL",
            date="2025-10-17",
            note="",
        )


def test_execute_save_saves_once():
    rows = [
        _row(
            "SAVE",
            EstimateLineCategory.REGULAR,
            gross=4.0,
            poly=0.5,
            net=3.5,
            fine=3.2375,
            wage=35.0,
        )
    ]

    database = _Database()
    service = EstimateEntryPersistenceService(
        EstimateEntrySnapshot.capture(rows, silver_rate=0.0)
    )

    outcome, prep = service.execute_save(
        voucher_no="DOIT",
        date="2025-10-17",
        note="",
        database=database,
    )

    assert outcome.success is True
    assert [save["voucher"] for save in database.saves] == ["DOIT"]
    assert list(prep.row_errors) == []


def test_build_row_states_from_items_roundtrip():
    items = [
        SaveItem(
            code="R1",
            row_number=1,
            name="Regular One",
            gross=5.0,
            poly=0.5,
            net_wt=4.5,
            purity=90.0,
            wage_rate=10.0,
            pieces=1,
            wage=45.0,
            fine=4.05,
            is_return=False,
            is_silver_bar=False,
            line_key="line-r1",
        ),
        SaveItem(
            code="RET",
            row_number=2,
            name="Return",
            gross=1.0,
            poly=0.1,
            net_wt=0.9,
            purity=80.0,
            wage_rate=0.0,
            pieces=1,
            wage=0.0,
            fine=0.72,
            is_return=True,
            is_silver_bar=False,
            wage_type="PC",
            line_key="line-ret",
        ),
    ]

    rows = EstimateEntryPersistenceService.build_row_states_from_items(items)
    assert [row.code for row in rows] == ["R1", "RET"]
    assert rows[0].category is EstimateLineCategory.REGULAR
    assert rows[1].category.is_return()
    assert rows[1].row_index == 2
    assert rows[1].wage_type == "PC"
    assert rows[0].line_key == "line-r1"
    assert rows[1].line_key == "line-ret"


# Saving ---------------------------------------------------------------------------


def _payload(**changes) -> SavePayload:
    ring = SaveItem(
        code="REG",
        row_number=1,
        name="Ring",
        gross=10.0,
        poly=1.0,
        net_wt=9.0,
        purity=90.0,
        wage_rate=50.0,
        pieces=1,
        wage=450.0,
        fine=8.1,
        is_return=False,
        is_silver_bar=False,
    )
    bar = SaveItem(
        code="BAR",
        row_number=2,
        name="Bar",
        gross=2.0,
        poly=0.0,
        net_wt=2.0,
        purity=99.0,
        wage_rate=0.0,
        pieces=1,
        wage=0.0,
        fine=1.98,
        is_return=False,
        is_silver_bar=True,
        line_key="line-bar",
    )
    values = {
        "voucher_no": "V100",
        "date": "2025-01-01",
        "silver_rate": 70000.0,
        "note": "",
        "last_balance_silver": 0.0,
        "last_balance_amount": 0.0,
        "items": (ring, bar),
        "regular_items": (ring,),
        "return_items": (bar,),
        "totals": {"net_fine": 8.1, "net_wage": 450.0},
    }
    return SavePayload(**{**values, **changes})


def test_saving_passes_bar_identity_in_the_single_atomic_save():
    database = _Database()
    database.save_result = EstimateSaveResult(bars_added=1)

    outcome = store_estimate(database, _payload())

    assert outcome.success
    assert outcome.bars_added == 1
    assert (
        outcome.message == "Estimate 'V100' saved successfully. 1 silver bar created."
    )
    assert len(database.saves) == 1
    (bar,) = database.saves[0]["returns"]
    assert bar["is_silver_bar"] is True
    assert (bar["net_wt"], bar["purity"], bar["line_key"]) == (2.0, 99.0, "line-bar")


def test_a_renumbered_save_names_the_old_number_and_every_bar_change():
    database = _Database()
    database.save_result = EstimateSaveResult(bars_updated=2, bars_removed=1)

    outcome = store_estimate(
        database, _payload(original_voucher_no="V099", draft_token="draft")
    )

    assert database.saves[0]["original_voucher_no"] == "V099"
    assert database.saves[0]["draft_token"] == "draft"
    assert outcome.message == (
        "Estimate 'V100' saved successfully. It was V099 before. "
        "2 silver bars updated. 1 unused silver bar removed."
    )


@pytest.mark.parametrize(
    "error,message",
    [
        (StorageError("database failure"), "Failed to save estimate 'V100'."),
        (RuntimeError("database failure"), "Unexpected error saving estimate 'V100'."),
    ],
)
def test_a_failed_save_says_why(error, message):
    database = _Database()
    database.save_error = error

    outcome = store_estimate(database, _payload())

    assert not outcome.success
    assert (outcome.message, outcome.error_detail) == (message, "database failure")


# Opening --------------------------------------------------------------------------


def _saved(**line):
    return {
        "header": {
            "voucher_no": "VX",
            "date": "2025-02-02",
            "silver_rate": 62000.0,
            "note": "Sample",
            "last_balance_silver": 2.5,
            "last_balance_amount": 300.0,
        },
        "items": [
            {
                "item_code": "ITM",
                "item_name": "Item",
                "gross": 5.0,
                "poly": 0.5,
                "net_wt": 4.5,
                "purity": 125.5,
                "wage_rate": 20.0,
                "pieces": 1,
                "wage": 90.0,
                "fine": 5.65,
                "is_return": 1,
                "is_silver_bar": 0,
                "line_key": "loaded-line",
                **line,
            }
        ],
    }


def test_opening_reads_the_header_and_lines_as_saved():
    database = _Database()
    database.estimate = _saved(wage_type="PC")

    loaded = load_saved_estimate(database, "VX")

    assert (loaded.voucher_no, loaded.date, loaded.note) == (
        "VX",
        "2025-02-02",
        "Sample",
    )
    assert (loaded.last_balance_silver, loaded.last_balance_amount) == (2.5, 300.0)
    (item,) = loaded.items
    assert item.is_return is True
    assert (item.wage_type, item.line_key) == ("PC", "loaded-line")
    assert (item.purity, item.fine) == (125.5, 5.65)
    assert database.item_lookups == []


def test_opening_an_unknown_number_gives_nothing():
    assert load_saved_estimate(_Database(), "VX") is None


@pytest.mark.parametrize(
    "catalog,expected",
    [
        ({"ITM": {"wage_type": "PC"}}, "PC"),
        ({"ITM": {"wage_type": ""}}, "WT"),
        ({}, "WT"),
    ],
)
def test_an_old_line_without_a_wage_type_takes_it_from_the_catalog(catalog, expected):
    database = _Database()
    database.items = catalog
    database.estimate = _saved()

    loaded = load_saved_estimate(database, "VX")

    assert loaded.items[0].wage_type == expected
    assert database.item_lookups == [["ITM"]]


@pytest.mark.parametrize("field", ["gross", "pieces", "id"])
def test_an_estimate_with_an_unreadable_line_is_not_opened(field):
    """Opening it without that line would delete the line at the next save."""
    database = _Database()
    database.estimate = _saved()
    good = database.estimate["items"][0]
    database.estimate["items"] = [good, {**good, "id": 2, field: "damaged"}]

    with pytest.raises(ValueError, match="Line 2 could not be read"):
        load_saved_estimate(database, "VX")
