import contextlib
import logging
import sqlite3

import pytest

from silverestimate.persistence.errors import RefusedError
from silverestimate.persistence.items_repository import ItemsRepository


class _DbStub:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.cursor = self.conn.cursor()
        self.logger = logging.getLogger("items-repo-test")
        self.cursor.execute("""
            CREATE TABLE items (
                code TEXT PRIMARY KEY,
                name TEXT,
                purity REAL,
                wage_type TEXT,
                wage_rate REAL,
                tunch TEXT
            )
            """)
        self.conn.commit()

    def request_flush(self):
        return None

    def close(self):
        with contextlib.suppress(Exception):
            self.cursor.close()
        self.conn.close()


def test_add_item_rejects_invalid_purity():
    db = _DbStub()
    try:
        repo = ItemsRepository(db)

        with pytest.raises(RefusedError):
            repo.add_item("BAD1", "Bad", -0.01, "WT", 10.0)
        db.cursor.execute("SELECT COUNT(*) AS c FROM items")
        assert db.cursor.fetchone()["c"] == 0
    finally:
        db.close()


def test_update_item_rejects_negative_wage_rate():
    db = _DbStub()
    try:
        repo = ItemsRepository(db)
        repo.add_item("OK1", "Valid", 95.0, "WT", 10.0)

        with pytest.raises(RefusedError):
            repo.update_item("OK1", "Still Valid", 95.0, "WT", -1.0)
        db.cursor.execute("SELECT wage_rate FROM items WHERE code = 'OK1'")
        assert db.cursor.fetchone()["wage_rate"] == 10.0
    finally:
        db.close()


def test_add_and_update_preserve_purity_and_tunch_above_100():
    db = _DbStub()
    try:
        repo = ItemsRepository(db)
        repo.add_item("HIGH", "High Tunch", 125.5, "WT", 10, tunch="125.50%")
        assert repo.get_item_by_code("HIGH")["purity"] == 125.5
        assert repo.get_item_by_code("HIGH")["tunch"] == "125.50%"
        repo.update_item("HIGH", "High Tunch", 250.25, "WT", 10, tunch="250.25%")
        assert repo.get_item_by_code("HIGH")["purity"] == 250.25
        assert repo.get_item_by_code("HIGH")["tunch"] == "250.25%"
    finally:
        db.close()


def test_tunch_is_optional_text_and_normalizes_non_string_inputs():
    db = _DbStub()
    try:
        repo = ItemsRepository(db)

        repo.add_item("BLANK", "Blank", 95.0, "WT", 10.0)
        repo.add_item("TEXT", "Text", 95.0, "WT", 10.0, tunch=" 92 + loss ")
        repo.add_item("ZERO", "Zero", 95.0, "WT", 10.0, tunch=0)

        assert repo.get_item_by_code("BLANK")["tunch"] is None
        assert repo.get_item_by_code("TEXT")["tunch"] == "92 + loss"
        assert repo.get_item_by_code("ZERO")["tunch"] == "0"
    finally:
        db.close()
