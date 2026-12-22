"""Regression coverage for failed writes and destructive reference cascades."""

import pytest

from silverestimate.persistence import schema
from silverestimate.persistence.errors import RefusedError, StorageError
from silverestimate.persistence.estimates_repository import EstimatesRepository
from silverestimate.persistence.items_repository import ItemsRepository
from silverestimate.persistence.silver_bar_command_repository import (
    SilverBarCommandRepository,
)
from tests.factories import estimate_totals, insert_silver_bar, regular_item
from tests.integration.test_repositories import FakeDB


@pytest.fixture
def db():
    database = FakeDB()
    schema.run_schema_setup(database)
    database.conn.execute("PRAGMA foreign_keys = ON")
    ItemsRepository(database).add_item("REG001", "Original", 92.5, "WT", 10)
    yield database
    database.conn.close()


def _save(db, voucher="1", **item_changes):
    """Save the estimate, as its open entry when it is already saved."""
    repository = EstimatesRepository(db)
    return repository.save_estimate_atomic(
        voucher,
        "2026-09-05",
        75,
        [regular_item(**item_changes)],
        [],
        estimate_totals(note="Original"),
        original_voucher_no=voucher if repository.estimate_exists(voucher) else None,
    )


def _snapshot(db):
    return {
        table: [tuple(row) for row in db.conn.execute(f"SELECT * FROM {table}")]
        for table in (
            "items",
            "estimates",
            "estimate_items",
            "silver_bars",
            "silver_bar_lists",
            "bar_transfers",
        )
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"gross": "bad"},
        {"pieces": 2**63},
        {"gross": float("nan")},
        {"fine": float("inf")},
    ],
)
def test_failed_update_preserves_original_and_allows_next_save(db, changes):
    _save(db)
    before = _snapshot(db)
    with pytest.raises(StorageError, match="Could not save estimate '1'"):
        _save(db, **changes)
    assert not db.conn.in_transaction
    assert _snapshot(db) == before
    _save(db, "2")


def test_sql_failure_after_deleting_old_lines_rolls_back_header_and_lines(db):
    _save(db)
    before = _snapshot(db)
    # An actual database error after the UPDATE and DELETE have already run.
    db.conn.execute("""CREATE TRIGGER reject_line BEFORE INSERT ON estimate_items
        BEGIN SELECT missing_function(); END""")
    with pytest.raises(StorageError):
        _save(db, gross=20)
    assert not db.conn.in_transaction
    assert _snapshot(db) == before
    db.conn.execute("DROP TRIGGER reject_line")
    _save(db, "2")


def test_commit_failure_rolls_back_completed_update(db):
    _save(db)
    before = _snapshot(db)
    connection = db.conn

    class FailingCommit:
        def __getattr__(self, name):
            return getattr(connection, name)

        def commit(self):
            raise RuntimeError("Injected commit failure")

    db.conn = FailingCommit()
    with pytest.raises(StorageError, match="commit failure"):
        _save(db, gross=20)
    assert not connection.in_transaction
    db.conn = connection
    assert _snapshot(db) == before
    _save(db, "2")


@pytest.mark.parametrize(
    "field", ["total_gross", "net_fine", "last_balance_silver", "last_balance_amount"]
)
def test_nonfinite_header_does_not_change_saved_estimate(db, field):
    _save(db)
    before = _snapshot(db)
    with pytest.raises(RefusedError, match="finite"):
        EstimatesRepository(db).save_estimate_atomic(
            "1",
            "2026-09-05",
            75,
            [regular_item()],
            [],
            estimate_totals(**{field: float("nan")}),
            original_voucher_no="1",
        )
    assert not db.conn.in_transaction
    assert _snapshot(db) == before


@pytest.mark.parametrize(
    "voucher,sort_key",
    [(str(2**63 - 1), 2**63 - 1), (str(2**63), None), ("9" * 100, None)],
)
def test_large_numeric_voucher_keeps_text_and_safe_sort_key(db, voucher, sort_key):
    _save(db, voucher)
    assert tuple(
        db.conn.execute("SELECT voucher_no, voucher_no_int FROM estimates").fetchone()
    ) == (voucher, sort_key)
    _save(db, "2")


def test_save_does_not_rollback_a_transaction_it_did_not_start(db):
    db.conn.execute("INSERT INTO items (code, name) VALUES ('PENDING', 'Pending')")
    with pytest.raises(StorageError):
        _save(db)
    assert db.conn.in_transaction
    assert db.conn.execute("SELECT 1 FROM items WHERE code = 'PENDING'").fetchone()
    db.conn.rollback()


@pytest.mark.parametrize("replace", [False, True])
def test_incomplete_snapshot_blocks_catalog_removal(db, replace):
    _save(db)
    db.conn.execute("UPDATE estimate_items SET item_code_snapshot = NULL")
    db.conn.commit()
    repository = ItemsRepository(db)
    item = repository.get_item_by_code("REG001")
    before = _snapshot(db)
    if replace:
        with pytest.raises(RefusedError, match="saved estimate.*REG001"):
            repository.upsert_item_catalog(
                [
                    {
                        "code": "NEW",
                        "name": "Replacement",
                        "purity": 90,
                        "wage_type": "WT",
                        "wage_rate": 5,
                    }
                ],
                replace_existing=True,
            )
    else:
        with pytest.raises(RefusedError, match="saved estimate.*REG001"):
            repository.delete_item("REG001")
    assert not db.conn.in_transaction
    assert _snapshot(db) == before
    assert repository.get_item_by_code("REG001") == item


def test_unreferenced_catalog_item_can_still_be_removed(db):
    ItemsRepository(db).delete_item("REG001")
    assert not db.conn.execute("SELECT 1 FROM items").fetchone()


def test_catalog_replacement_can_keep_referenced_codes_and_remove_unused_ones(db):
    _save(db)
    items = ItemsRepository(db)
    items.add_item("UNUSED", "Unused", 90, "WT", 1)
    summary = items.upsert_item_catalog(
        [
            {
                "code": "REG001",
                "name": "Updated",
                "purity": 92.5,
                "wage_type": "WT",
                "wage_rate": 10,
            }
        ],
        replace_existing=True,
    )
    assert summary == {"inserted": 0, "updated": 1, "deleted": 1, "total": 1}
    assert (
        db.conn.execute("SELECT item_code FROM estimate_items").fetchone()[0]
        == "REG001"
    )
    assert items.get_item_by_code("REG001")["name"] == "Updated"


def test_reference_guard_protects_legacy_lowercase_catalog_code(db):
    db.conn.execute("INSERT INTO items (code, name) VALUES ('legacy', 'Legacy')")
    db.conn.execute(
        "INSERT INTO estimates (voucher_no, date) VALUES ('legacy', '2026-09-05')"
    )
    db.conn.execute(
        "INSERT INTO estimate_items (voucher_no, item_code) VALUES ('legacy', 'legacy')"
    )
    db.conn.commit()
    before = _snapshot(db)
    with pytest.raises(RefusedError, match="legacy"):
        ItemsRepository(db).upsert_item_catalog([], replace_existing=True)
    assert _snapshot(db) == before


@pytest.mark.parametrize("state", ["Assigned", "Issued", "Returned to stock"])
def test_estimate_deletion_preserves_listed_and_issued_bars(db, state):
    _save(db)
    commands = SilverBarCommandRepository(db)
    bar = insert_silver_bar(db, "1", 5, 99.9)
    bar_list = commands.add_bars_to_list([bar], note="Protected")
    if state != "Assigned":
        commands.issue_printed_list(bar_list.list_id, bar_list.signature)
    if state == "Returned to stock":
        commands.reactivate_list(bar_list.list_id)
        commands.remove_list_bars(bar_list.list_id, [bar])
    before = _snapshot(db)
    with pytest.raises(RefusedError, match="silver bar"):
        EstimatesRepository(db).delete_single_estimate("1")
    assert not db.conn.in_transaction
    assert _snapshot(db) == before


def test_unused_in_stock_bar_does_not_block_estimate_deletion(db):
    _save(db)
    assert insert_silver_bar(db, "1", 5, 99.9)
    EstimatesRepository(db).delete_single_estimate("1")
    assert not db.conn.execute("SELECT 1 FROM silver_bars").fetchone()
