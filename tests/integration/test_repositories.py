import logging
from datetime import datetime
from types import SimpleNamespace

import pytest

from silverestimate.persistence import schema
from silverestimate.persistence.database_driver import dbapi as sqlite3
from silverestimate.persistence.errors import RefusedError, StorageError
from silverestimate.persistence.estimates_repository import (
    EstimatesRepository,
    fetch_estimate_history,
)
from silverestimate.persistence.items_repository import (
    ItemsRepository,
    fetch_item_catalog_rows,
)
from silverestimate.persistence.silver_bar_command_repository import (
    SilverBarCommandRepository,
)
from silverestimate.persistence.silver_bar_query_repository import (
    SilverBarQueryRepository,
)
from tests.factories import (
    estimate_totals,
    insert_silver_bar,
    regular_item,
    return_item,
    silver_bar_item,
)


class FakeDB:
    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.cursor = self.conn.cursor()
        self.logger = logging.getLogger("test")

    def _table_exists(self, table_name: str) -> bool:
        self.cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        )
        return self.cursor.fetchone() is not None

    def _column_exists(self, table_name: str, column_name: str) -> bool:
        if not self._table_exists(table_name):
            return False
        self.cursor.execute(f"PRAGMA table_info({table_name})")
        return any(row["name"] == column_name for row in self.cursor.fetchall())

    def _check_schema_version(self) -> int:
        if not self._table_exists("schema_version"):
            return 0
        self.cursor.execute("SELECT MAX(version) FROM schema_version")
        row = self.cursor.fetchone()
        return row[0] if row and row[0] is not None else 0

    def _update_schema_version(self, new_version: int) -> bool:
        self.cursor.execute(
            "INSERT INTO schema_version (version, applied_date) VALUES (?, ?)",
            (new_version, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        return True


@pytest.fixture()
def fake_db():
    db = FakeDB()
    schema.run_schema_setup(db)
    yield db
    db.conn.close()


def test_items_repository_roundtrip(fake_db):
    repo = ItemsRepository(fake_db)
    repo.add_item("ITM001", "Sample Item", 92.5, "P", 10.0, tunch="92 + wastage")
    fetched = repo.get_item_by_code("ITM001")
    assert fetched["name"] == "Sample Item"
    assert fetched["tunch"] == "92 + wastage"


def test_estimate_lookup_keeps_saved_tunch(fake_db):
    items_repo = ItemsRepository(fake_db)
    estimates_repo = EstimatesRepository(fake_db)
    items_repo.add_item("REG001", "Original", 92.5, "WT", 10, tunch="91.25%")
    estimates_repo.save_estimate_atomic(
        "T-1", "2026-07-19", 75, [regular_item()], [], estimate_totals()
    )
    items_repo.update_item("REG001", "Changed", 80, "PC", 20, tunch="Market")
    assert (
        estimates_repo.get_estimate_by_voucher("T-1")["items"][0]["tunch"] == "91.25%"
    )


def test_current_schema_setup_revalidates_mandatory_indexes_and_foreign_keys(fake_db):
    statements = []
    fake_db.conn.set_trace_callback(statements.append)

    schema.run_schema_setup(fake_db)

    normalized = [statement.strip().upper() for statement in statements]
    assert any(statement.startswith("BEGIN IMMEDIATE") for statement in normalized)
    assert any("CREATE INDEX" in statement for statement in normalized)
    assert any("FOREIGN_KEY_CHECK" in statement for statement in normalized)
    assert any(statement.startswith("COMMIT") for statement in normalized)


def test_item_catalog_keyset_pages_do_not_duplicate_rows(fake_db):
    repo = ItemsRepository(fake_db)
    result = repo.upsert_item_catalog(
        [
            {
                "code": code,
                "name": f"Item {code}",
                "purity": 90.0,
                "wage_type": "P",
                "wage_rate": 1.0,
            }
            for code in ("A001", "A002", "A003", "B001")
        ]
    )
    assert result == {"inserted": 4, "updated": 0, "deleted": 0, "total": 4}

    assert _codes(fake_db, "A") == ["A001", "A002", "A003"]


def test_estimate_history_reads_header_totals(fake_db):
    fake_db.cursor.executemany(
        "INSERT INTO estimates "
        "(voucher_no, voucher_no_int, date, total_gross, total_net) "
        "VALUES (?, ?, '2026-07-15', ?, ?)",
        [
            ("1", 1, 10.0, 9.0),
            ("2", 2, 20.0, 18.0),
            ("3", 3, 30.0, 27.0),
        ],
    )
    fake_db.conn.commit()

    history = fetch_estimate_history(fake_db.cursor)

    assert [row["voucher_no"] for row in history] == ["3", "2", "1"]
    assert [row["total_gross"] for row in history] == [30.0, 20.0, 10.0]


def test_schema_setup_creates_current_schema(fake_db):
    fake_db.cursor.execute("SELECT MAX(version) AS v FROM schema_version")
    row = fake_db.cursor.fetchone()
    assert row["v"] == schema.CURRENT_SCHEMA_VERSION
    assert fake_db._column_exists("items", "tunch")
    columns = {
        column["name"]: column["type"]
        for column in fake_db.conn.execute("PRAGMA table_info(items)").fetchall()
    }
    assert columns["tunch"].upper() == "TEXT"
    assert fake_db._column_exists("estimates", "voucher_no_int")
    assert fake_db._column_exists("estimate_items", "wage_type")
    assert fake_db._column_exists("estimate_items", "line_key")
    assert fake_db._column_exists("silver_bars", "source_line_key")
    fake_db.cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' "
        "AND name='idx_sbars_status_list_weight_date_id'"
    )
    assert fake_db.cursor.fetchone() is not None


def test_schema_setup_rolls_back_all_domain_changes_when_version_stage_fails():
    class FailingDB(FakeDB):
        def _update_schema_version(self, new_version: int) -> bool:
            raise sqlite3.OperationalError("injected schema creation failure")

    db = FailingDB()
    try:
        with pytest.raises(sqlite3.OperationalError, match="injected"):
            schema.run_schema_setup(db)
        assert db._table_exists("schema_version") is False
        assert db._table_exists("items") is False
    finally:
        db.conn.close()


def test_schema_setup_rejects_historical_versions_without_mutation():
    db = FakeDB()
    try:
        db.cursor.execute("""
            CREATE TABLE schema_version (
                id INTEGER PRIMARY KEY,
                version INTEGER NOT NULL,
                applied_date TEXT NOT NULL
            )
        """)
        db.cursor.execute(
            "INSERT INTO schema_version (version, applied_date) VALUES (?, ?)",
            (7, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        db.conn.commit()

        with pytest.raises(RuntimeError, match="Unsupported database schema version 7"):
            schema.run_schema_setup(db)
        assert db._check_schema_version() == 7
        assert db._table_exists("items") is False
    finally:
        db.conn.close()


def test_items_repository_returns_plain_dicts(fake_db):
    repo = ItemsRepository(fake_db)
    repo.add_item("NEW123", "New Item", 91.0, "WT", 12.0)

    fetched = repo.get_item_by_code("NEW123")
    assert isinstance(fetched, dict)
    assert fetched["name"] == "New Item"


def _codes(db, term):
    return [row["code"] for row in fetch_item_catalog_rows(db.cursor, term)]


def test_items_repository_search_matches_anywhere_with_prefix_matches_first(fake_db):
    repo = ItemsRepository(fake_db)
    repo.add_item("PABC01", "Plain", 91.0, "WT", 5.0)
    repo.add_item("ZABC99", "X-Ray", 91.0, "WT", 5.0, tunch="50%_off")
    repo.add_item("ZZ1", "Abacus", 91.0, "WT", 5.0)
    repo.add_item("ZZ2", "Other", 91.0, "WT", 5.0, tunch="AB note")

    def codes(term):
        return _codes(fake_db, term)

    # Matches at the start come first, whichever field they are in.
    assert codes("ab") == ["ZZ1", "ZZ2", "PABC01", "ZABC99"]
    assert codes("BC99") == ["ZABC99"]
    # One character is enough, also in the middle.
    assert codes("x") == ["ZABC99"]
    assert codes("9") == ["ZABC99"]
    assert codes("Q") == []
    # Characters with a meaning in LIKE are only themselves.
    assert codes("%") == codes("_") == codes("0%_o") == ["ZABC99"]
    assert codes("\\") == []


def test_item_search_lists_prefix_matches_by_code_and_then_the_rest(fake_db):
    repo = ItemsRepository(fake_db)
    for code in ("XAB2", "AB3", "OTHER", "AB1", "CAB", "XAB1", "AB2"):
        repo.add_item(code, "Item", 91.0, "WT", 5.0)

    assert _codes(fake_db, "ab") == ["AB1", "AB2", "AB3", "CAB", "XAB1", "XAB2"]


def test_items_repository_batch_fetch_returns_normalized_codes(fake_db):
    repo = ItemsRepository(fake_db)
    repo.add_item("abc001", "Alpha Brace", 91.0, "WT", 5.0)
    repo.add_item("PC001", "Pendant", 88.0, "PC", 12.0)

    rows = repo.get_items_by_codes(["ABC001", "pc001", "missing"])

    assert set(rows.keys()) == {"ABC001", "PC001"}
    assert rows["ABC001"]["name"] == "Alpha Brace"
    assert rows["PC001"]["wage_type"] == "PC"


def test_items_repository_selection_search_ranking_and_limit(fake_db):
    repo = ItemsRepository(fake_db)
    repo.add_item("BAD2", "Metal Ring", 75.0, "WT", 20.0)
    repo.add_item("AD01", "Classic Chain", 91.5, "WT", 12.5)
    repo.add_item("ZZ10", "Adorn Pendant", 88.0, "PC", 3.0)
    repo.add_item("AXAD", "Roadline Anklet", 80.0, "WT", 9.75)

    rows, truncated = repo.search_items_for_selection("AD", limit=3)
    codes = [row["code"] for row in rows]
    assert codes == ["AD01", "ZZ10", "AXAD"]
    assert truncated is True

    rows_full, truncated_full = repo.search_items_for_selection("AD", limit=10)
    codes_full = [row["code"] for row in rows_full]
    assert codes_full == ["AD01", "ZZ10", "AXAD", "BAD2"]
    assert truncated_full is False


def test_estimates_repository_save_and_fetch(fake_db):
    repo = EstimatesRepository(fake_db)
    ItemsRepository(fake_db).add_item("ITM001", "Sample Item", 92.5, "WT", 10.0)
    repo.save_estimate_atomic(
        voucher_no="100",
        date="2025-01-01",
        silver_rate=75000.0,
        regular_items=[
            regular_item(
                code="ITM001",
                name="Sample Item",
                gross=10.0,
                poly=0.0,
                net_wt=10.0,
                purity=92.5,
                wage_rate=10.0,
                pieces=1,
                wage=100.0,
                fine=9.25,
            )
        ],
        return_items=[],
        totals=estimate_totals(
            total_gross=10.0,
            total_net=10.0,
            net_fine=9.25,
            net_wage=100.0,
            note="Test estimate",
        ),
    )
    data = repo.get_estimate_by_voucher("100")
    assert data["header"]["voucher_no"] == "100"
    assert len(data["items"]) == 1
    assert data["items"][0]["wage_type"] == "WT"


def test_estimates_repository_returns_first_estimate_date(fake_db):
    repo = EstimatesRepository(fake_db)
    assert repo.get_first_estimate_date() is None

    repo.save_estimate_atomic(
        voucher_no="901",
        date="2025-03-10",
        silver_rate=71000.0,
        regular_items=[],
        return_items=[],
        totals=estimate_totals(
            total_gross=0.0, total_net=0.0, net_fine=0.0, net_wage=0.0
        ),
    )
    repo.save_estimate_atomic(
        voucher_no="902",
        date="2025-01-12",
        silver_rate=71000.0,
        regular_items=[],
        return_items=[],
        totals=estimate_totals(
            total_gross=0.0, total_net=0.0, net_fine=0.0, net_wage=0.0
        ),
    )
    repo.save_estimate_atomic(
        voucher_no="903",
        date="2025-02-05",
        silver_rate=71000.0,
        regular_items=[],
        return_items=[],
        totals=estimate_totals(
            total_gross=0.0, total_net=0.0, net_fine=0.0, net_wage=0.0
        ),
    )

    assert repo.get_first_estimate_date() == "2025-01-12"


def test_estimates_repository_numeric_voucher_order_and_next_value(fake_db):
    repo = EstimatesRepository(fake_db)
    for voucher in ("2", "10", "A1"):
        repo.save_estimate_atomic(
            voucher_no=voucher,
            date="2025-03-10",
            silver_rate=71000.0,
            regular_items=[],
            return_items=[],
            totals=estimate_totals(
                total_gross=0.0, total_net=0.0, net_fine=0.0, net_wage=0.0
            ),
        )

    ordered = [row["voucher_no"] for row in fetch_estimate_history(fake_db.cursor)]
    assert ordered[:2] == ["10", "2"]
    assert ordered[-1] == "A1"
    assert repo.generate_voucher_no() == "11"


def test_estimates_repository_generate_voucher_falls_back_when_only_non_numeric(
    fake_db,
):
    repo = EstimatesRepository(fake_db)
    for voucher in ("A-10", "B-20"):
        repo.save_estimate_atomic(
            voucher_no=voucher,
            date="2025-03-10",
            silver_rate=71000.0,
            regular_items=[],
            return_items=[],
            totals=estimate_totals(
                total_gross=0.0, total_net=0.0, net_fine=0.0, net_wage=0.0
            ),
        )
    assert repo.generate_voucher_no() == "1"


def test_save_estimate_reports_missing_item_code(fake_db):
    repo = EstimatesRepository(fake_db)
    missing_item = regular_item(
        code="MISSING001",
        name="Missing Item",
        gross=1.0,
        poly=0.0,
        net_wt=1.0,
        purity=90.0,
        wage_rate=0.0,
        pieces=1,
        wage=0.0,
        fine=0.9,
    )
    totals = estimate_totals(total_gross=1.0, total_net=1.0, net_fine=0.9, net_wage=0.0)
    with pytest.raises(RefusedError, match="MISSING001"):
        repo.save_estimate_atomic(
            voucher_no="404",
            date="2025-01-05",
            silver_rate=71000.0,
            regular_items=[missing_item],
            return_items=[],
            totals=totals,
        )


def test_silver_bar_query_unassigned_only_filter(fake_db):
    commands = SilverBarCommandRepository(fake_db)
    queries = SilverBarQueryRepository(fake_db)

    free_bar = insert_silver_bar(fake_db, "U1", 11.0, 99.0)
    assigned_bar = insert_silver_bar(fake_db, "U2", 12.0, 99.0)
    commands.add_bars_to_list([assigned_bar], note="Filter List")

    all_rows = queries.get_silver_bars()
    assert {row["bar_id"] for row in all_rows} == {free_bar, assigned_bar}

    unassigned_rows = queries.get_silver_bars(unassigned_only=True)
    assert {row["bar_id"] for row in unassigned_rows} == {free_bar}


def test_silver_bar_repository_reactivates_an_issued_list(fake_db):
    commands = SilverBarCommandRepository(fake_db)
    first_bar = insert_silver_bar(fake_db, "ISSUE1", 7.5, 99.0)
    second_bar = insert_silver_bar(fake_db, "ISSUE2", 8.5, 98.0)
    snapshot = commands.add_bars_to_list([first_bar, second_bar], note="Issued List")
    list_id = snapshot.list_id
    commands.issue_printed_list(list_id, snapshot.signature)

    def list_state():
        issued = fake_db.conn.execute(
            "SELECT issued_date FROM silver_bar_lists WHERE list_id = ?", (list_id,)
        ).fetchone()[0]
        statuses = {
            row[0]
            for row in fake_db.conn.execute(
                "SELECT status FROM silver_bars WHERE list_id = ?", (list_id,)
            )
        }
        return issued, statuses

    issued_date, statuses = list_state()
    assert issued_date is not None
    assert statuses == {"Issued"}

    commands.reactivate_list(list_id)
    assert list_state() == (None, {"Assigned"})
    with pytest.raises(RefusedError, match="."):
        commands.reactivate_list(list_id)


def test_estimate_repository_load_preserves_item_types(fake_db):
    repo = EstimatesRepository(fake_db)
    items_repo = ItemsRepository(fake_db)
    items_repo.add_item("REG001", "Regular Item", 91.6, "WT", 15.0)
    items_repo.add_item("RET001", "Return Item", 80.0, "WT", 0.0)
    items_repo.add_item("BAR001", "Silver Bar", 99.9, "WT", 0.0)
    voucher = "500"
    regular_payload = regular_item(
        code="REG001",
        name="Regular Item",
        gross=12.0,
        poly=1.0,
        net_wt=11.0,
        purity=91.6,
        wage_rate=15.0,
        pieces=2,
        wage=165.0,
        fine=10.076,
    )
    return_payload = return_item(
        code="RET001",
        name="Return Item",
        gross=2.0,
        poly=0.2,
        net_wt=1.8,
        purity=80.0,
        wage_rate=0.0,
        pieces=1,
        wage=0.0,
        fine=1.44,
    )
    bar_payload = silver_bar_item(
        code="BAR001",
        name="Silver Bar",
        gross=5.0,
        poly=0.0,
        net_wt=5.0,
        purity=99.9,
        wage_rate=0.0,
        pieces=1,
        wage=0.0,
        fine=4.995,
    )
    totals = estimate_totals(
        total_gross=12.0,
        total_net=11.0,
        net_fine=10.076,
        net_wage=165.0,
        note="Test persistence",
    )

    repo.save_estimate_atomic(
        voucher_no=voucher,
        date="2025-03-01",
        silver_rate=68000.0,
        regular_items=[regular_payload],
        return_items=[return_payload, bar_payload],
        totals=totals,
    )

    loaded = repo.get_estimate_by_voucher(voucher)
    assert loaded is not None
    items = {item["item_code"]: item for item in loaded["items"]}

    assert items["REG001"]["is_return"] == 0
    assert items["REG001"]["is_silver_bar"] == 0
    assert items["REG001"]["gross"] == pytest.approx(12.0)
    assert items["REG001"]["fine"] == pytest.approx(10.076)

    assert items["RET001"]["is_return"] == 1
    assert items["RET001"]["is_silver_bar"] == 0
    assert items["RET001"]["net_wt"] == pytest.approx(1.8)
    assert items["RET001"]["fine"] == pytest.approx(1.44)

    assert items["BAR001"]["is_return"] == 0
    assert items["BAR001"]["is_silver_bar"] == 1
    assert items["BAR001"]["net_wt"] == pytest.approx(5.0)
    assert items["BAR001"]["fine"] == pytest.approx(4.995)


BAR = {
    "code": "BAR001",
    "name": "Bar",
    "purity": 99.0,
    "wage_type": "WT",
    "wage_rate": 0.0,
}
STORAGE_CALLS = {
    "find item": lambda db: ItemsRepository(db).get_item_by_code("REG001"),
    "find items": lambda db: ItemsRepository(db).get_items_by_codes(["REG001"]),
    "pick item": lambda db: ItemsRepository(db).search_items_for_selection("REG"),
    "add item": lambda db: ItemsRepository(db).add_item("A", "A", 90, "WT", 1),
    "update item": lambda db: ItemsRepository(db).update_item("A", "A", 90, "WT", 1),
    "delete item": lambda db: ItemsRepository(db).delete_item("A"),
    "import items": lambda db: ItemsRepository(db).upsert_item_catalog([BAR]),
    "next number": lambda db: EstimatesRepository(db).generate_voucher_no(),
    "find estimate": lambda db: EstimatesRepository(db).get_estimate_by_voucher("1"),
    "estimate exists": lambda db: EstimatesRepository(db).estimate_exists("1"),
    "first date": lambda db: EstimatesRepository(db).get_first_estimate_date(),
    "save estimate": lambda db: EstimatesRepository(db).save_estimate_atomic(
        "1", "2026-09-05", 75, [regular_item()], [], estimate_totals()
    ),
    "delete estimate": lambda db: EstimatesRepository(db).delete_single_estimate("1"),
    "delete estimates": lambda db: EstimatesRepository(db).delete_all_estimates(),
    "read bars": lambda db: SilverBarQueryRepository(db).get_silver_bars(),
    "read list": lambda db: SilverBarQueryRepository(db).get_list_snapshot(1),
    "add to list": lambda db: SilverBarCommandRepository(db).add_bars_to_list([1]),
    "reopen list": lambda db: SilverBarCommandRepository(db).reactivate_list(1),
}


@pytest.mark.parametrize("call", STORAGE_CALLS.values(), ids=STORAGE_CALLS)
def test_a_closed_database_is_never_an_empty_answer(call) -> None:
    db = SimpleNamespace(
        conn=None, cursor=None, logger=logging.getLogger("test.missing-db")
    )

    with pytest.raises(StorageError, match="The database is not open"):
        call(db)


class _BrokenDatabase:
    """Every statement fails, as on a disk that stopped answering."""

    in_transaction = False

    def execute(self, *_args, **_kwargs):
        raise sqlite3.OperationalError("injected storage fault")

    executemany = execute

    def rollback(self):
        raise AssertionError("There was no transaction of ours to roll back.")


@pytest.mark.parametrize("call", STORAGE_CALLS.values(), ids=STORAGE_CALLS)
def test_a_failing_database_is_never_an_empty_answer(call, caplog) -> None:
    broken = _BrokenDatabase()
    db = SimpleNamespace(
        conn=broken, cursor=broken, logger=logging.getLogger("test.broken-db")
    )

    with pytest.raises(StorageError, match="injected storage fault") as failure:
        call(db)

    assert not isinstance(failure.value, RefusedError)
    assert isinstance(failure.value.__cause__, sqlite3.OperationalError)
    assert "injected storage fault" in caplog.text


def test_missing_records_are_told_apart_from_failures(fake_db) -> None:
    items, estimates = ItemsRepository(fake_db), EstimatesRepository(fake_db)

    assert items.get_item_by_code("NONE") is None
    assert items.get_items_by_codes(["NONE"]) == {}
    assert estimates.get_estimate_by_voucher("404") is None
    assert estimates.estimate_exists("404") is False
    with pytest.raises(RefusedError, match="was not found"):
        items.update_item("NONE", "None", 90, "WT", 1)
    with pytest.raises(RefusedError, match="was not found"):
        items.delete_item("NONE")
    with pytest.raises(RefusedError, match="was not found"):
        estimates.delete_single_estimate("404")
    assert not fake_db.conn.in_transaction
