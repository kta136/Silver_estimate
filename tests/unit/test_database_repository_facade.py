from silverestimate.persistence.database_repository_facade import (
    DatabaseRepositoryFacadeMixin,
)


class _StubItemRepo:
    def __init__(self):
        self.calls = []

    def add_item(self, *args):
        self.calls.append(("add_item", args))
        return "added"

    def get_items_by_codes(self, codes):
        values = tuple(codes)
        self.calls.append(("get_items_by_codes", values))
        return {code: {"code": code} for code in values}

    def upsert_item_catalog(self, items, *, replace_existing=False):
        values = tuple(items)
        self.calls.append(("upsert_item_catalog", values, replace_existing))
        return {"inserted": 1, "updated": 1, "deleted": 0, "total": len(values)}


class _StubEstimateRepo:
    def __init__(self):
        self.calls = []

    def get_first_estimate_date(self):
        self.calls.append(("get_first_estimate_date", ()))
        return "2025-01-01"


class _StubSilverBarCommandRepo:
    def __init__(self):
        self.calls = []

    def add_bars_to_list(self, bar_ids, list_id, note):
        self.calls.append(("add_bars_to_list", (bar_ids, list_id, note)))
        return 17


class _StubSilverBarQueryRepo:
    def __init__(self):
        self.calls = []

    def get_silver_bars(self, **kwargs):
        self.calls.append(("get_silver_bars", kwargs))
        return ["bars"]


class _FacadeHarness(DatabaseRepositoryFacadeMixin):
    def __init__(self):
        self.items_repo = _StubItemRepo()
        self.estimates_repo = _StubEstimateRepo()
        self.silver_bar_command_repo = _StubSilverBarCommandRepo()
        self.silver_bar_query_repo = _StubSilverBarQueryRepo()


def test_item_facade_delegates():
    facade = _FacadeHarness()

    assert facade.add_item("ITM001", "Sample", 92.5, "WT", 10.0) == "added"
    assert facade.upsert_item_catalog([{"code": "ITM001"}], replace_existing=True) == {
        "inserted": 1,
        "updated": 1,
        "deleted": 0,
        "total": 1,
    }
    assert facade.get_items_by_codes(["ITM001", "ITM002"]) == {
        "ITM001": {"code": "ITM001"},
        "ITM002": {"code": "ITM002"},
    }

    assert facade.items_repo.calls == [
        ("add_item", ("ITM001", "Sample", 92.5, "WT", 10.0)),
        ("upsert_item_catalog", ({"code": "ITM001"},), True),
        ("get_items_by_codes", ("ITM001", "ITM002")),
    ]


def test_estimate_facade_delegates_first_date_lookup():
    facade = _FacadeHarness()

    assert facade.get_first_estimate_date() == "2025-01-01"
    assert facade.estimates_repo.calls == [("get_first_estimate_date", ())]


def test_silver_bar_facade_delegates_keyword_arguments():
    facade = _FacadeHarness()

    assert facade.add_bars_to_list([3, 4], note="Test List") == 17
    assert facade.get_silver_bars(
        status="In Stock",
        unassigned_only=True,
    ) == ["bars"]
    assert facade.silver_bar_command_repo.calls == [
        ("add_bars_to_list", ([3, 4], None, "Test List"))
    ]
    assert facade.silver_bar_query_repo.calls == [
        (
            "get_silver_bars",
            {
                "status": "In Stock",
                "estimate_voucher_no": None,
                "unassigned_only": True,
            },
        ),
    ]
