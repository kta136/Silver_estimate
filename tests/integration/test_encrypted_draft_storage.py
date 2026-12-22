"""Recovery is encrypted, transactional and part of the database lifecycle."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.persistence.draft_repository import DraftRepository
from silverestimate.persistence.errors import StorageError
from tests.factories import estimate_totals, regular_item


@pytest.fixture
def db(tmp_path):
    manager = DatabaseManager(
        str(tmp_path / "live.db"), "password", device_secret=b"D" * 32
    )
    manager.add_item("REG001", "Regular", 90, "WT", 1)
    yield manager
    manager.close()


def test_abrupt_process_exit_preserves_encrypted_recovery(tmp_path):
    path = tmp_path / "crashed.db"
    canary = "PRIVATE_UNFINISHED_ENTRY_CANARY"
    code = """
import os,sys
from silverestimate.persistence.database_manager import DatabaseManager
db=DatabaseManager(sys.argv[1], 'password', device_secret=b'D'*32)
assert db.draft_repository.write('draft-token','UNFINISHED',sys.argv[2],expected_token=None)
os._exit(0)
"""
    subprocess.run(
        [sys.executable, "-c", code, str(path), canary],
        check=True,
        timeout=20,
        env=dict(os.environ, PYTHONPATH=str(Path.cwd())),
    )
    for file in tmp_path.iterdir():
        assert canary.encode() not in file.read_bytes()
    manager = DatabaseManager(str(path), "password", device_secret=b"D" * 32)
    try:
        assert manager.draft_repository.load().payload == canary
        assert manager.conn.execute("SELECT COUNT(*) FROM estimates").fetchone()[0] == 0
        assert (
            manager.conn.execute("SELECT COUNT(*) FROM silver_bars").fetchone()[0] == 0
        )
    finally:
        manager.close()


def test_autosave_never_commits_another_transaction_and_waits_for_maintenance(db):
    db.conn.execute("INSERT INTO items(code,name) VALUES('PENDING','pending')")
    assert not db.draft_repository.write("token", "1", "draft", expected_token=None)
    assert db.conn.in_transaction
    db.conn.rollback()
    assert db.get_item_by_code("PENDING") is None
    with db._broker.maintenance():
        assert not db.draft_repository.write("token", "1", "draft", expected_token=None)
    assert db.draft_repository.write("token", "1", "draft", expected_token=None)


def test_failed_update_preserves_old_copy_and_connection_policy(db):
    repository = db.draft_repository
    assert repository.write("token", "1", "before", expected_token=None)
    timeout = db.conn.execute("PRAGMA busy_timeout").fetchone()[0]
    db.conn.execute(
        "CREATE TRIGGER fail_draft BEFORE UPDATE ON estimate_draft BEGIN SELECT RAISE(ABORT, 'Injected draft failure'); END"
    )
    with pytest.raises(Exception, match="Injected"):
        repository.write("token", "1", "after", expected_token="token")
    assert repository.load().payload == "before"
    assert not db.conn.in_transaction
    assert db.conn.execute("PRAGMA busy_timeout").fetchone()[0] == timeout


def test_an_undecided_copy_is_neither_replaced_nor_in_the_way(db):
    repository = db.draft_repository
    assert repository.write("first", "1", "original", expected_token=None)
    assert not repository.delete("second")
    assert repository.write("second", "2", "typed now", expected_token=None)
    assert repository.load().payload == "typed now"
    assert repository.load(exclude="second").payload == "original"


def _save(db, voucher="1", *, draft_token=None):
    return db.save_estimate_atomic(
        voucher,
        "2026-09-06",
        75,
        [regular_item()],
        [],
        estimate_totals(),
        draft_token=draft_token,
    )


def test_estimate_save_clears_its_own_draft_atomically(db):
    assert db.draft_repository.write("token", "1", "draft", expected_token=None)
    db.conn.execute(
        "CREATE TRIGGER fail_save BEFORE INSERT ON estimates BEGIN SELECT RAISE(ABORT, 'Injected'); END"
    )
    with pytest.raises(StorageError, match="Injected"):
        _save(db, draft_token="token")
    assert db.draft_repository.load().payload == "draft"
    db.conn.execute("DROP TRIGGER fail_save")
    _save(db, draft_token="token")
    assert db.draft_repository.load() is None


@pytest.mark.parametrize("voucher", ["1", "OTHER"])
def test_saving_another_entry_keeps_the_recovery_copy(db, voucher):
    """A shared voucher number is not ownership; only the token is."""
    assert db.draft_repository.write("token", voucher, "draft", expected_token=None)
    _save(db)
    assert db.draft_repository.load().payload == "draft"


@pytest.mark.parametrize("closed", [True, False], ids=["closed", "maintenance"])
def test_an_unavailable_database_is_not_a_missing_estimate(db, monkeypatch, closed):
    """Restoring a copy would otherwise open it as a new estimate."""
    _save(db)
    assert db.draft_repository.saved_mark("1")
    assert db.draft_repository.saved_mark("2") is None

    unavailable = DraftRepository(
        lambda: None if closed else db.conn, lambda: not closed
    )
    with pytest.raises(StorageError, match="unavailable"):
        unavailable.saved_mark("1")


def test_a_copy_kept_for_later_frees_the_slot_and_can_be_taken_back(db):
    repository = db.draft_repository
    assert repository.write("older", "1", "first", expected_token=None)
    assert repository.keep("older")
    assert repository.write("newer", "1", "second", expected_token=None)
    assert repository.load().token == "newer"
    assert repository.load(exclude="newer").payload == "first"

    # Taking a copy back sets aside the one it takes the place of.
    assert repository.reclaim("older")
    assert repository.load().token == "older"
    assert repository.load(exclude="older").payload == "second"
    assert repository.delete("newer")
    assert repository.write("older", "1", "continued", expected_token="older")
    assert repository.load().payload == "continued"
    assert repository.delete("older")
    assert repository.load() is None


def test_a_kept_copy_can_be_discarded_without_touching_the_open_entry(db):
    repository = db.draft_repository
    assert repository.write("older", "1", "first", expected_token=None)
    assert repository.keep("older")
    assert repository.write("newer", "2", "second", expected_token=None)
    assert repository.delete("older")
    assert repository.load().token == "newer"
    assert repository.load(exclude="newer") is None


def test_backup_rekey_and_restore_preserve_recovery(db, tmp_path):
    assert db.draft_repository.write(
        "token", "1", "original draft", expected_token=None
    )
    backup = db.create_encrypted_backup(tmp_path / "backup.sedbbackup")
    db.change_passwords("new-password")
    assert db.draft_repository.load().payload == "original draft"
    assert db.draft_repository.write(
        "token", "1", "later draft", expected_token="token"
    )
    path = db.database_path
    db.restore_encrypted_backup(backup.path, "password")
    reopened = DatabaseManager(path, "new-password", device_secret=b"D" * 32)
    try:
        assert reopened.draft_repository.load().payload == "original draft"
    finally:
        reopened.close()


@pytest.mark.parametrize("operation", ["delete_all_estimates", "drop_tables"])
def test_deliberate_purge_removes_recovery(db, operation):
    assert db.draft_repository.write("token", "1", "draft", expected_token=None)
    getattr(db, operation)()
    if operation == "drop_tables":
        db.setup_database()
    assert db.draft_repository.load() is None
