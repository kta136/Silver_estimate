from typing import Dict, Iterable, List, Optional

import pytest

from silverestimate.domain.estimate_save import EstimateSaveResult
from silverestimate.persistence.errors import StorageError
from silverestimate.presenter import (
    EstimateEntryPresenter,
    LoadedEstimate,
    SaveItem,
    SavePayload,
)


class FakeRepository:
    def __init__(self):
        self.generated_voucher = "V001"
        self.load_estimate_response: Optional[Dict] = None
        self.save_calls: List[Dict] = []
        self.save_result = EstimateSaveResult()
        self.fail_with: Optional[Exception] = None
        self.fetch_item_map: Dict[str, Dict] = {}
        self.fetch_items_calls: List[List[str]] = []
        self.deleted_vouchers: List[str] = []

    def generate_voucher_no(self) -> str:
        self._fail_when_asked()
        return self.generated_voucher

    def get_estimate_by_voucher(self, voucher_no: str) -> Optional[Dict]:
        return self.load_estimate_response

    def get_item_by_code(self, code: str) -> Optional[Dict]:
        self._fail_when_asked()
        return self.fetch_item_map.get(code)

    def get_items_by_codes(self, codes: Iterable[str]) -> Dict[str, Dict]:
        self._fail_when_asked()
        requested = [str(code) for code in codes]
        self.fetch_items_calls.append(requested)
        return {
            code: self.fetch_item_map[code]
            for code in requested
            if code in self.fetch_item_map
        }

    def save_estimate_atomic(
        self,
        voucher_no: str,
        date: str,
        silver_rate: float,
        regular_items: Iterable[Dict],
        return_items: Iterable[Dict],
        totals: Dict,
        *,
        original_voucher_no: Optional[str] = None,
        draft_token: Optional[str] = None,
    ) -> EstimateSaveResult:
        self.save_calls.append(
            {
                "voucher": voucher_no,
                "date": date,
                "silver_rate": silver_rate,
                "regular": list(regular_items),
                "returns": list(return_items),
                "totals": totals,
                "original": original_voucher_no,
                "draft": draft_token,
            }
        )
        self._fail_when_asked()
        return self.save_result

    def _fail_when_asked(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    def delete_single_estimate(self, voucher_no: str) -> None:
        self._fail_when_asked()
        self.deleted_vouchers.append(voucher_no)


class FakeView:
    def __init__(self):
        self.voucher_number: Optional[str] = None
        self.status_messages: List[str] = []
        self.history_return: Optional[str] = None
        self.apply_loaded_estimate_result = True
        self.loaded_estimate: Optional[LoadedEstimate] = None
        self.history_called = False
        self.populate_row_calls: List[Dict] = []
        self.prompt_return: Optional[Dict] = None

    def set_voucher_number(self, voucher_no: str) -> None:
        self.voucher_number = voucher_no

    def show_status(
        self, message: str, timeout: int = 3000, level: str = "info"
    ) -> None:
        self.status_messages.append(message)

    def populate_row(self, row_index: int, item_data: Dict) -> None:
        self.populate_row_calls.append({"row": row_index, "item": item_data})

    def prompt_item_selection(self, code: str) -> Optional[Dict]:
        return self.prompt_return

    def open_history_dialog(self) -> Optional[str]:
        self.history_called = True
        return self.history_return

    def apply_loaded_estimate(self, loaded: LoadedEstimate) -> bool:
        self.loaded_estimate = loaded
        return self.apply_loaded_estimate_result


@pytest.fixture
def presenter_fixtures():
    repo = FakeRepository()
    view = FakeView()
    presenter = EstimateEntryPresenter(view, repo)
    return presenter, view, repo


def _make_sample_payload() -> SavePayload:
    regular = SaveItem(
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
    totals = {
        "total_gross": 12.0,
        "total_net": 11.0,
        "net_fine": 8.1,
        "net_wage": 450.0,
    }
    return SavePayload(
        voucher_no="V100",
        date="2025-01-01",
        silver_rate=70000.0,
        note="",
        last_balance_silver=0.0,
        last_balance_amount=0.0,
        items=(regular, bar),
        regular_items=(regular,),
        return_items=(bar,),
        totals=totals,
    )


def test_open_history_successful_load(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    view.history_return = "V123"
    repo.load_estimate_response = {
        "header": {
            "voucher_no": "V123",
            "date": "2025-01-02",
            "silver_rate": 65000.0,
            "note": "Loaded",
            "last_balance_silver": 1.0,
            "last_balance_amount": 500.0,
        },
        "items": [
            {
                "item_code": "R1",
                "item_name": "Ring",
                "gross": 10.0,
                "poly": 1.0,
                "net_wt": 9.0,
                "purity": 90.0,
                "wage_rate": 50.0,
                "pieces": 1,
                "wage": 450.0,
                "fine": 8.1,
                "is_return": 0,
                "is_silver_bar": 0,
            }
        ],
    }

    presenter.open_history()

    assert view.history_called
    assert view.loaded_estimate is not None
    assert view.loaded_estimate.voucher_no == "V123"
    assert view.status_messages[-1] == "Loaded estimate V123 from history."


def test_open_history_no_selection(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    view.history_return = None

    presenter.open_history()

    assert view.history_called
    assert view.status_messages[-1] == "No estimate selected from history."


def test_open_history_not_found(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    view.history_return = "MISSING"
    repo.load_estimate_response = None

    presenter.open_history()

    assert view.status_messages[-1] == "Estimate MISSING no longer exists."


def test_open_history_apply_failure(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    view.history_return = "V200"
    repo.load_estimate_response = {"header": {}, "items": []}
    view.apply_loaded_estimate_result = False

    presenter.open_history()

    assert view.status_messages[-1] == "Estimate V200 could not be opened."


def test_handle_item_code_prompts_selection_when_code_missing(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    repo.fetch_item_map = {}
    view.prompt_return = {
        "code": "ALT1",
        "name": "Alt Item",
        "purity": 92.0,
        "wage_type": "WT",
        "wage_rate": 11.0,
    }

    ok = presenter.handle_item_code(2, "bad")

    assert ok is True
    assert view.populate_row_calls[-1]["row"] == 2
    assert view.populate_row_calls[-1]["item"]["code"] == "ALT1"
    assert view.status_messages[-1] == "Item 'ALT1' selected."


def test_handle_item_code_cancel_selection_reports_not_found(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    repo.fetch_item_map = {}
    view.prompt_return = None

    ok = presenter.handle_item_code(1, "missing")

    assert ok is False
    assert view.populate_row_calls == []
    assert view.status_messages[-1] == "Item 'MISSING' not found."


def test_save_estimate_passes_bar_identity_in_the_single_atomic_save(
    presenter_fixtures,
):
    presenter, view, repo = presenter_fixtures
    payload = _Make_sample_payload()
    repo.save_result = EstimateSaveResult(bars_added=1)

    outcome = presenter.save_estimate(payload)

    assert outcome.success
    assert outcome.bars_added == 1
    assert "saved successfully" in outcome.message
    assert len(repo.save_calls) == 1
    bar = next(item for item in repo.save_calls[0]["returns"] if item["is_silver_bar"])
    assert (bar["net_wt"], bar["purity"], bar["line_key"]) == (2.0, 99.0, "line-bar")


def test_save_estimate_failure_returns_error(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    payload = _Make_sample_payload()
    repo.fail_with = StorageError("database failure")

    outcome = presenter.save_estimate(payload)

    assert not outcome.success
    assert outcome.error_detail == "database failure"
    assert "Failed to save" in outcome.message


def test_delete_estimate_asks_the_database(presenter_fixtures):
    presenter, view, repo = presenter_fixtures

    presenter.delete_estimate("V500")
    assert repo.deleted_vouchers == ["V500"]

    repo.fail_with = StorageError("database failure")
    with pytest.raises(StorageError, match="database failure"):
        presenter.delete_estimate("V501")


def test_a_failed_number_leaves_the_box_empty_and_says_so(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    view.set_voucher_number("7")
    repo.fail_with = StorageError("database failure")

    assert presenter.generate_voucher() == ""

    assert view.voucher_number == ""
    assert view.status_messages == ["database failure"]


def test_a_failed_item_lookup_is_not_an_unknown_code(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    view.prompt_return = {"code": "OTHER"}
    repo.fail_with = StorageError("database failure")

    with pytest.raises(StorageError, match="database failure"):
        presenter.handle_item_code(1, "REG")

    # Choosing another item would answer a question nobody asked.
    assert view.populate_row_calls == []


def test_load_estimate_transforms_database_response(presenter_fixtures):
    presenter, view, repo = presenter_fixtures
    repo.load_estimate_response = {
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
                "purity": 91.0,
                "wage_rate": 20.0,
                "pieces": 1,
                "wage_type": "PC",
                "wage": 90.0,
                "fine": 4.095,
                "is_return": 1,
                "is_silver_bar": 0,
                "line_key": "loaded-line",
            }
        ],
    }

    loaded = presenter.load_estimate("VX")

    assert isinstance(loaded, LoadedEstimate)
    assert loaded.voucher_no == "VX"
    assert len(loaded.items) == 1
    assert loaded.items[0].is_return is True
    assert loaded.items[0].wage_type == "PC"
    assert loaded.items[0].line_key == "loaded-line"
    assert repo.fetch_items_calls == []


def test_load_estimate_uses_batched_fallback_for_missing_wage_type(
    presenter_fixtures,
):
    presenter, view, repo = presenter_fixtures
    repo.fetch_item_map = {
        "WT001": {
            "code": "WT001",
            "wage_type": "WT",
            "wage_rate": 10.0,
        }
    }
    repo.load_estimate_response = {
        "header": {"voucher_no": "VX"},
        "items": [
            {
                "item_code": "WT001",
                "item_name": "Item",
                "gross": 5.0,
                "poly": 0.5,
                "net_wt": 4.5,
                "purity": 91.0,
                "wage_rate": 20.0,
                "pieces": 1,
                "wage": 90.0,
                "fine": 4.095,
                "is_return": 0,
                "is_silver_bar": 0,
            }
        ],
    }

    loaded = presenter.load_estimate("VX")

    assert loaded is not None
    assert loaded.items[0].wage_type == "WT"
    assert repo.fetch_items_calls == [["WT001"]]


# Helpers -----------------------------------------------------------------


def _Make_sample_payload() -> SavePayload:
    return _make_sample_payload()


@pytest.mark.parametrize("field", ["gross", "pieces", "id"])
def test_an_estimate_with_an_unreadable_line_is_not_opened(presenter_fixtures, field):
    """Opening it without that line would delete the line at the next save."""
    presenter, _view, repo = presenter_fixtures
    good = {"id": 1, "item_code": "REG", "gross": 10.0, "pieces": 1}
    repo.get_estimate_by_voucher = lambda _number: {
        "header": {"voucher_no": "5"},
        "items": [good, {**good, "id": 2, field: "damaged"}],
    }
    with pytest.raises(ValueError, match="Line 2 could not be read"):
        presenter.load_estimate("5")
