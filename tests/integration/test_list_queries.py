"""The list queries on the real encrypted database: filters, order and indexes."""

import pytest

from silverestimate.persistence import schema
from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.persistence.estimates_repository import fetch_estimate_history
from silverestimate.persistence.silver_bar_query_repository import (
    SilverBarsSnapshotRepository,
    build_history_bars_query,
)


@pytest.fixture
def list_db(tmp_path):
    db = DatabaseManager(
        str(tmp_path / "lists.db"), "test-pass", device_secret=b"Q" * 32
    )
    with db.conn:
        db.conn.executemany(
            "INSERT INTO estimates(voucher_no,voucher_no_int,date,note) VALUES (?,?,?,?)",
            [
                (code, number, "2026-09-06", "Needle" if i % 2 else "Other")
                for i, (code, number) in enumerate(
                    [
                        ("1", 1),
                        ("02", 2),
                        ("2", 2),
                        ("10", 10),
                        ("A", None),
                        ("Z", None),
                        (str(2**63), None),
                    ]
                )
            ],
        )
        db.conn.execute(
            "INSERT INTO silver_bar_lists(list_identifier,creation_date) VALUES ('List','2026-09-06')"
        )
        db.conn.executemany(
            "INSERT INTO silver_bars(estimate_voucher_no,weight,purity,fine_weight,status,date_added,list_id) VALUES (?,?,?,?,?,?,?)",
            [
                (
                    "02" if i % 2 else "1",
                    10 + i % 3,
                    90 + i % 2,
                    9,
                    ["In Stock", "Assigned", "Issued"][i % 3],
                    [None, "", "2026-01-31", "2026-02-01"][i % 4],
                    None if i % 3 == 0 else 1,
                )
                for i in range(24)
            ],
        )
        db.conn.executemany(
            "INSERT INTO items(code,name) VALUES (?,?)",
            [(f"I{i}", f"Item {i}") for i in range(5)],
        )
    yield db
    db.close()


@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"status_text": "In Stock"},
        {"status_text": "Assigned"},
        {"voucher_term": "needle"},
        {"voucher_term": "02"},
        {"weight_text": "1"},
        {"weight_text": "11"},
        {"weight_text": "11.00"},
        {"voucher_term": "needle", "weight_text": "11", "status_text": "Issued"},
    ],
)
def test_bar_history_matches_independent_filter_and_date_order(list_db, filters):
    db = list_db
    repo = SilverBarsSnapshotRepository(db.open_read_connection)
    expected = []
    for row in db.conn.execute(
        "SELECT sb.*, e.note FROM silver_bars sb LEFT JOIN estimates e ON e.voucher_no=sb.estimate_voucher_no"
    ):
        if filters.get("status_text") and row["status"] != filters["status_text"]:
            continue
        term = filters.get("voucher_term", "").lower()
        if (
            term
            and term not in row["estimate_voucher_no"].lower()
            and term not in row["note"].lower()
        ):
            continue
        weight = filters.get("weight_text")
        if weight and not f"{row['weight']:.2f}".startswith(weight):
            continue
        expected.append(dict(row))
    expected.sort(
        key=lambda row: (row["date_added"] or "", row["bar_id"]), reverse=True
    )
    found = [row["bar_id"] for row in repo.search_history_bars(**filters)]
    assert found == [row["bar_id"] for row in expected]


def test_estimate_history_lists_the_highest_number_first_and_other_vouchers_last(
    list_db,
):
    history = fetch_estimate_history(list_db.conn.cursor())
    assert [row["voucher_no"] for row in history] == [
        *("10", "2", "02", "1"),
        *("Z", "A", str(2**63)),
    ]


def test_repeated_indexes_are_dropped_and_their_lookups_stay_indexed(list_db):
    db = list_db
    for name in schema.REPEATED_INDEXES:
        db.conn.execute(f"CREATE INDEX {name} ON items(name)")
    db.conn.commit()
    schema.run_schema_setup(db)
    present = {
        row[0]
        for row in db.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    assert not present & set(schema.REPEATED_INDEXES)
    for query in (
        "SELECT * FROM items WHERE code = 'A'",
        "SELECT * FROM estimates WHERE voucher_no = '1'",
        "SELECT MAX(voucher_no_int) FROM estimates",
        "SELECT * FROM estimate_items WHERE voucher_no = '1'",
        "SELECT * FROM silver_bars WHERE estimate_voucher_no = '1'",
        "SELECT * FROM silver_bars WHERE status = 'Issued'",
        "SELECT * FROM silver_bar_lists WHERE list_identifier = 'L'",
    ):
        [step] = db.conn.execute(f"EXPLAIN QUERY PLAN {query}")
        assert step[3].startswith("SEARCH"), query


def test_missing_order_indexes_are_recreated_without_changing_records(list_db):
    db = list_db
    names = [
        "idx_estimates_history_order",
        "idx_sbars_history_order",
        "idx_sbars_status_history_order",
        "idx_sbars_available_order",
    ]
    for name in names:
        db.conn.execute(f"DROP INDEX {name}")
    db.conn.commit()
    before = [tuple(row) for row in db.conn.execute("SELECT * FROM silver_bars")]
    schema.run_schema_setup(db)
    assert db._check_schema_version() == 10
    assert before == [
        tuple(row) for row in db.conn.execute("SELECT * FROM silver_bars")
    ]
    statements = [
        build_history_bars_query(),
        build_history_bars_query(status_text="In Stock"),
    ]
    for statement in statements:
        plan = " ".join(
            str(row[3])
            for row in db.conn.execute(
                "EXPLAIN QUERY PLAN " + statement.query, statement.params
            )
        )
        assert "TEMP B-TREE" not in plan
