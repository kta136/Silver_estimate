import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest

from silverestimate.domain.numeric_policy import fixed_decimal
from silverestimate.domain.silver_bar_workspace import normalize_weight_prefix
from silverestimate.persistence.repository_results import RepositoryFailureKind
from silverestimate.persistence.schema import run_schema_setup
from silverestimate.persistence.silver_bar_command_repository import (
    SilverBarCommandRepository,
)
from silverestimate.persistence.silver_bar_query_repository import (
    SilverBarsSnapshotRepository,
)
from tests.silver_bar_workspace_support import bar_list_count, seed_workspace_db


@pytest.fixture
def db(tmp_path):
    database = seed_workspace_db(tmp_path)
    yield database
    database.close()


def search(db, prefix, **kwargs):
    reader = SilverBarsSnapshotRepository(db.open_read_connection)
    return reader.search_weight_prefix(prefix, **kwargs)


def test_prefix_search_entire_inventory_duplicates_and_decimal_policy(db):
    page = search(db, "40", limit=2)
    assert [bar["weight"] for bar in page.items] == [40, 40]
    following = search(db, "40", cursor=page.next_cursor, limit=2)
    assert [bar["weight"] for bar in following.items] == [40.25, 402.5]
    assert not following.has_more
    assert [b["weight"] for b in search(db, "040.").items] == [
        40,
        40,
        40.25,
    ]
    db.conn.execute("UPDATE silver_bars SET weight = 40.005 WHERE bar_id = 1")
    db.conn.commit()
    assert search(db, "40.01").items[0]["bar_id"] == 1


@pytest.mark.parametrize(
    "text", ["", "nan", "inf", "-40", "4e1", "%", "40.001", "40_", "40.."]
)
def test_invalid_prefix_cannot_broaden_search(text):
    with pytest.raises(ValueError):
        normalize_weight_prefix(text)


@pytest.mark.parametrize("text", ["", "   "])
def test_blank_search_pages_all_available_inventory_in_weight_order(db, text):
    db.add_bars_to_list([3]).unwrap()
    issued = db.add_bars_to_list([4]).unwrap()
    db.issue_printed_list(issued.list_id, issued.signature).unwrap()
    reader = SilverBarsSnapshotRepository(db.open_read_connection)
    rows, cursor = [], None
    while True:
        page = reader.search_weight_prefix(text, cursor=cursor, limit=2)
        rows.extend(page.items)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert [bar["bar_id"] for bar in rows] == [6, 1, 2, 7, 5]
    assert rows[0]["purity"] == 125.5
    assert rows[0]["fine_weight"] == 12.55
    assert all(bar["status"] == "In Stock" and bar["list_id"] is None for bar in rows)


@pytest.mark.parametrize("text", ["nan", "inf", "-40", "4e1", "%", "40.001", "40_"])
def test_invalid_query_does_not_fall_back_to_all_inventory(db, text):
    with pytest.raises(ValueError):
        search(db, text)


def test_add_autocreates_one_list_reserves_and_removes_without_identity_loss(db):
    snapshot = db.add_bars_to_list([1], note="Morning").unwrap()
    assert len(snapshot.bars) == 1
    assert snapshot.details["list_note"] == "Morning"
    assert snapshot.bars[0]["status"] == "Assigned"
    assert 1 not in [b["bar_id"] for b in search(db, "40").items]
    assert db.add_bars_to_list([1]).failure.kind == RepositoryFailureKind.CONFLICT
    assert bar_list_count(db) == 1
    removed = db.remove_list_bars(snapshot.list_id, [1]).unwrap()
    assert not removed.bars
    assert (
        db.conn.execute(
            "SELECT source_line_key FROM silver_bars WHERE bar_id=1"
        ).fetchone()[0]
        == "bar-0"
    )
    assert [
        r[0]
        for r in db.conn.execute(
            "SELECT to_status FROM bar_transfers WHERE silver_bar_id=1 ORDER BY id"
        )
    ] == ["Assigned", "In Stock"]


def test_storage_failure_rolls_back_first_add_and_optimizer_batch(db):
    db.conn.execute("""CREATE TRIGGER reject_bar BEFORE UPDATE ON silver_bars
                    WHEN NEW.bar_id = 2 BEGIN SELECT RAISE(ABORT, 'Injected failure'); END""")
    db.conn.commit()
    result = db.add_bars_to_list([1, 2])
    assert result.failure.kind == RepositoryFailureKind.STORAGE
    assert bar_list_count(db) == 0
    assert db.conn.execute("SELECT count(*) FROM bar_transfers").fetchone()[0] == 0
    assert (
        db.conn.execute("SELECT status FROM silver_bars WHERE bar_id=1").fetchone()[0]
        == "In Stock"
    )


def test_conflicting_bulk_remove_is_atomic_and_issued_list_is_read_only(db):
    snapshot = db.add_bars_to_list([1, 2]).unwrap()
    assert db.remove_list_bars(snapshot.list_id, [1, 3]).failure
    assert len(db.get_silver_bar_list_snapshot(snapshot.list_id).bars) == 2
    issued = db.issue_printed_list(snapshot.list_id, snapshot.signature).unwrap()
    assert issued.issued and all(b["status"] == "Issued" for b in issued.bars)
    assert db.add_bars_to_list([3], issued.list_id).failure
    assert db.remove_list_bars(issued.list_id).failure
    assert db.save_active_list_note(issued.list_id, "changed").failure
    assert db.delete_active_list(issued.list_id).failure


def test_issue_detects_printed_snapshot_changes_and_rollback(db):
    snapshot = db.add_bars_to_list([1, 2]).unwrap()
    db.save_active_list_note(snapshot.list_id, "Changed").unwrap()
    assert db.issue_printed_list(snapshot.list_id, snapshot.signature).failure
    current = db.get_silver_bar_list_snapshot(snapshot.list_id)
    db.conn.execute("""CREATE TRIGGER reject_issue BEFORE UPDATE ON silver_bars
                    WHEN NEW.bar_id = 2 AND NEW.status = 'Issued'
                    BEGIN SELECT RAISE(ABORT, 'Issue failure'); END""")
    db.conn.commit()
    assert db.issue_printed_list(current.list_id, current.signature).failure
    after = db.get_silver_bar_list_snapshot(current.list_id)
    assert after.signature == current.signature
    assert not after.issued


def test_above_100_purity_survives_reopen_print_issue_and_reactivation(db):
    snapshot = db.add_bars_to_list([6]).unwrap()
    assert snapshot.weight == 10
    assert snapshot.fine_weight == 12.55
    from silverestimate.ui.silver_bar_print_document import SilverBarListPrintDocument

    document = SilverBarListPrintDocument.from_rows(snapshot.details, snapshot.bars)
    assert document.bars[0].purity == 125.5
    assert document.bars[0].fine_weight == 12.55
    issued = db.issue_printed_list(snapshot.list_id, snapshot.signature).unwrap()
    assert db.reactivate_silver_bar_list(issued.list_id).succeeded
    reopened = db.get_silver_bar_list_snapshot(issued.list_id)
    assert not reopened.issued
    assert fixed_decimal(reopened.fine_weight, 2) == "12.55"


def test_snapshot_worker_uses_separate_connection_and_same_prefix_rules(db):
    snapshot = db.add_bars_to_list([6]).unwrap()
    output = []

    def read():
        reader = SilverBarsSnapshotRepository(db.open_read_connection)
        output.append(reader.search_weight_prefix("40"))
        output.append(reader.get_list_snapshot(snapshot.list_id))

    thread = threading.Thread(target=read)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert len(output[0].items) == 4
    assert output[1].signature == snapshot.signature


def test_delete_and_clear_release_every_bar_and_preserve_history(db):
    snapshot = db.add_bars_to_list([1, 2, 3]).unwrap()
    assert not db.remove_list_bars(snapshot.list_id).unwrap().bars
    assert db.add_bars_to_list([1, 2], snapshot.list_id).succeeded
    assert db.delete_active_list(snapshot.list_id).succeeded
    assert bar_list_count(db) == 0
    assert (
        db.conn.execute(
            "SELECT count(*) FROM silver_bars WHERE status='In Stock'"
        ).fetchone()[0]
        == 7
    )
    assert db.conn.execute("SELECT count(*) FROM bar_transfers").fetchone()[0] == 10


def _number(result):
    identifier = result.unwrap().details["list_identifier"]
    day, _, number = identifier.rpartition("-")
    return day, int(number)


def test_the_number_of_a_deleted_list_is_never_used_again(db):
    day, first = _number(db.add_bars_to_list([1]))
    latest = db.add_bars_to_list([2])
    assert _number(latest) == (day, first + 1)
    assert db.delete_active_list(latest.unwrap().list_id).succeeded

    # The deleted list may have been printed under its number, which stays given
    # out even when the bars go with it.
    db.conn.execute("DELETE FROM silver_bars WHERE bar_id = 2")
    db.conn.commit()
    assert _number(db.add_bars_to_list([3])) == (day, first + 2)


@pytest.mark.parametrize("missing", [True, False])
def test_lists_made_without_remembering_the_number_count_too(db, missing):
    day, _ = _number(db.add_bars_to_list([1]))
    db.conn.execute("UPDATE silver_bar_lists SET list_identifier = ?", (f"{day}-007",))
    if missing:
        db.conn.execute("DROP TABLE bar_list_numbers")
    db.conn.commit()
    run_schema_setup(db)

    db.conn.execute("DELETE FROM silver_bar_lists")
    db.conn.commit()
    assert _number(db.add_bars_to_list([2])) == (day, 8)


def test_a_refused_list_change_is_logged_with_its_reason(db, caplog):
    snapshot = db.add_bars_to_list([1]).unwrap()
    db.issue_printed_list(snapshot.list_id, snapshot.signature).unwrap()

    with caplog.at_level("WARNING"):
        result = db.add_bars_to_list([2], snapshot.list_id)

    assert result.failure.kind == RepositoryFailureKind.CONFLICT
    assert result.failure.message in caplog.text


def test_competing_first_adds_create_exactly_one_list(tmp_path):
    """Competing writers must never reserve the same bar in two saved lists."""
    path = tmp_path / "race.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE estimates(voucher_no TEXT PRIMARY KEY, note TEXT);
            CREATE TABLE silver_bar_lists(list_id INTEGER PRIMARY KEY, list_identifier TEXT UNIQUE, creation_date TEXT, list_note TEXT, issued_date TEXT);
            CREATE TABLE silver_bars(bar_id INTEGER PRIMARY KEY, estimate_voucher_no TEXT, weight REAL, purity REAL, fine_weight REAL, status TEXT, list_id INTEGER);
            CREATE TABLE bar_transfers(transfer_no TEXT, date TEXT, silver_bar_id INTEGER, list_id INTEGER, from_status TEXT, to_status TEXT, notes TEXT);
            CREATE TABLE bar_list_numbers(day TEXT PRIMARY KEY, last_number INTEGER NOT NULL);
            INSERT INTO estimates VALUES ('1', '');
            INSERT INTO silver_bars VALUES (1, '1', 10, 125.5, 12.55, 'In Stock', NULL);
        """)
    gate = threading.Barrier(2)
    results = []

    def add():
        connection = sqlite3.connect(path, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            repository = SilverBarCommandRepository(
                SimpleNamespace(conn=connection, cursor=connection.cursor())
            )
            gate.wait(timeout=5)
            results.append(repository.add_bars_to_list([1]))
        finally:
            connection.close()

    threads = [threading.Thread(target=add) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    assert sorted(result.succeeded for result in results) == [False, True]
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT count(*) FROM silver_bar_lists").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM bar_transfers").fetchone()[0] == 1
