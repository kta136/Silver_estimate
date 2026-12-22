import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from silverestimate.persistence.silver_bar_query_repository import (
    SilverBarsSnapshotRepository,
)


def _seed_snapshot_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript("""
            CREATE TABLE estimates (
                voucher_no TEXT PRIMARY KEY,
                note TEXT
            );
            CREATE TABLE silver_bar_lists (
                list_id INTEGER PRIMARY KEY,
                list_identifier TEXT,
                list_note TEXT,
                creation_date TEXT,
                issued_date TEXT
            );
            CREATE TABLE silver_bars (
                bar_id INTEGER PRIMARY KEY AUTOINCREMENT,
                estimate_voucher_no TEXT,
                weight REAL,
                purity REAL,
                fine_weight REAL,
                date_added TEXT,
                status TEXT,
                list_id INTEGER
            );
        """)
        conn.executemany(
            "INSERT INTO estimates (voucher_no, note) VALUES (?, ?)",
            [
                ("V001", "Alpha"),
                ("V002", "Beta"),
                ("V003", "Gamma"),
                ("V004", "Delta"),
                ("V005", "Epsilon"),
            ],
        )
        conn.executemany(
            """
            INSERT INTO silver_bar_lists
            (list_id, list_identifier, list_note, creation_date, issued_date)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (1, "LIST-001", "Active", "2026-02-10 09:00:00", None),
                (2, "LIST-002", "Issued", "2026-02-11 09:00:00", "2026-02-12 09:00:00"),
            ],
        )
        conn.executemany(
            """
            INSERT INTO silver_bars
            (estimate_voucher_no, weight, purity, fine_weight, date_added, status, list_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("V001", 10.0, 99.0, 9.90, "2026-02-10 10:00:00", "In Stock", None),
                ("V002", 11.0, 98.0, 10.78, "2026-02-10 11:00:00", "In Stock", None),
                ("V003", 12.0, 97.0, 11.64, "2026-02-10 12:00:00", "Assigned", 1),
                ("V004", 13.0, 96.0, 12.48, "2026-02-10 13:00:00", "Issued", 2),
                ("V005", 9.5, 95.0, 9.03, "2026-02-10 14:00:00", "Assigned", 1),
            ],
        )
        conn.commit()
    finally:
        conn.close()


def _connection_factory(path: Path):
    def open_connection(_cancel_event=None):
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        return connection

    return open_connection


def test_snapshot_repository_history_search_filters_by_note_and_status(tmp_path):
    db_path = tmp_path / "snapshot.sqlite"
    _seed_snapshot_db(db_path)

    repo = SilverBarsSnapshotRepository(_connection_factory(db_path))
    [bar] = repo.search_history_bars(
        voucher_term="Delta",
        weight_text="13.0",
        status_text="Issued",
    )

    assert bar["estimate_voucher_no"] == "V004"
    assert bar["list_identifier"] == "LIST-002"


def test_snapshot_repository_closes_connections_after_queries(tmp_path):
    db_path = tmp_path / "snapshot.sqlite"
    _seed_snapshot_db(db_path)
    opened = []

    def connect(cancel_event=None):
        opened.append(_connection_factory(db_path)(cancel_event))
        return opened[-1]

    repo = SilverBarsSnapshotRepository(connect)
    [bar] = repo.search_history_bars(voucher_term="V001")

    assert bar["estimate_voucher_no"] == "V001"
    [connection] = opened
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


def test_list_history_includes_empty_lists_and_complete_totals(tmp_path):
    path = tmp_path / "snapshot.sqlite"
    _seed_snapshot_db(path)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "INSERT INTO silver_bar_lists (list_id, list_identifier, list_note) "
            "VALUES (3, 'LIST-003', 'Empty')"
        )
        conn.execute(
            "INSERT INTO silver_bars (weight, purity, fine_weight, list_id) "
            "VALUES (10, 125.5, 12.55, 1)"
        )
    repo = SilverBarsSnapshotRepository(_connection_factory(path))
    empty, issued, active = repo.get_list_history()

    assert [row["list_id"] for row in (empty, issued, active)] == [3, 2, 1]
    assert empty["bar_count"] == empty["weight"] == empty["fine_weight"] == 0
    assert active["bar_count"] == 3
    assert active["weight"] == 31.5
    assert active["fine_weight"] == pytest.approx(33.22)


@pytest.mark.parametrize(
    "state, search, ids",
    [
        ("All", "", [2, 1]),
        ("Active", "", [1]),
        ("Issued", "", [2]),
        ("All", "LIST-001", [1]),
        ("All", "Issued", [2]),
        ("Active", "Issued", []),
    ],
)
def test_list_history_search_and_state_filter(tmp_path, state, search, ids):
    path = tmp_path / "snapshot.sqlite"
    _seed_snapshot_db(path)
    repo = SilverBarsSnapshotRepository(_connection_factory(path))
    lists = repo.get_list_history(state=state, search_term=search)
    assert [row["list_id"] for row in lists] == ids
