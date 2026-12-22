"""Durable maintenance against real disposable encrypted databases."""

import contextlib
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from silverestimate.persistence import database_manager as storage
from silverestimate.persistence.database_driver import SqlCipherConnectionBroker
from silverestimate.persistence.database_manager import (
    DatabaseManager,
    MaintenanceStatus,
)
from silverestimate.persistence.storage_metadata import StorageMetadataError

SECRET = b"S" * 32


@pytest.fixture
def manager(tmp_path):
    db = DatabaseManager(str(tmp_path / "live.db"), "password", device_secret=SECRET)
    db.conn.execute("INSERT INTO items(code,name) VALUES('A','Saved')")
    db.conn.commit()
    yield db
    db.close()


def test_all_writers_use_full_wal_durability(manager):
    assert manager.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert manager.conn.execute("PRAGMA synchronous").fetchone()[0] == 2

    def check_worker():
        conn, _ = manager._broker.open_writer()
        try:
            return conn.execute("PRAGMA synchronous").fetchone()[0]
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(check_worker).result(timeout=10) == 2


def test_worker_backup_uses_its_own_connections(manager, tmp_path, monkeypatch):
    owner = threading.get_ident()
    opened_on = []
    original = SqlCipherConnectionBroker.open_writer

    def track(self, **kwargs):
        opened_on.append(threading.get_ident())
        return original(self, **kwargs)

    monkeypatch.setattr(SqlCipherConnectionBroker, "open_writer", track)
    main_connection = manager.conn
    with ThreadPoolExecutor(max_workers=1) as pool:
        backup = pool.submit(
            manager.create_encrypted_backup, tmp_path / "copy.sedbbackup"
        ).result(timeout=10)
        assert backup.status is MaintenanceStatus.SUCCESS
    assert opened_on and all(thread != owner for thread in opened_on)
    assert manager.conn is main_connection
    assert item_name(manager) == "Saved"


@pytest.mark.parametrize("failure", ["flush", "publish"])
def test_failed_backup_preserves_previous_archive_and_releases_maintenance(
    manager, tmp_path, monkeypatch, failure
):
    destination = tmp_path / "copy.sedbbackup"
    manager.create_encrypted_backup(destination)
    before = destination.read_bytes()

    def fail(*args):
        raise OSError("injected storage failure")

    monkeypatch.setattr(storage.os, "fsync" if failure == "flush" else "replace", fail)
    with pytest.raises(OSError, match="injected"):
        manager.create_encrypted_backup(destination)
    assert destination.read_bytes() == before
    assert not list(tmp_path.glob(".silverestimate-backup-*"))
    with manager._broker.open_read_connection() as reader:
        assert reader.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def rename_item(db, name):
    db.conn.execute("UPDATE items SET name=? WHERE code='A'", (name,))
    db.conn.commit()


def item_name(db):
    return db.conn.execute("SELECT name FROM items WHERE code='A'").fetchone()[0]


def reopen(tmp_path):
    return DatabaseManager(str(tmp_path / "live.db"), "password", device_secret=SECRET)


def files_beside(tmp_path):
    return {path.name for path in tmp_path.iterdir()} - {"live.db", "copy.sedbbackup"}


def test_restore_replaces_the_data_at_once_and_keeps_a_copy(manager, tmp_path):
    backup = manager.create_encrypted_backup(tmp_path / "copy.sedbbackup")
    rename_item(manager, "Later")
    assert Path(f"{manager.database_path}-wal").stat().st_size, "needs a live log"

    outcome = manager.restore_encrypted_backup(backup.path, "password")

    assert outcome.status is MaintenanceStatus.SUCCESS
    assert manager.conn is None
    assert files_beside(tmp_path) == {"live.pre-restore.sqlcipher"}
    restored = reopen(tmp_path)
    try:
        assert item_name(restored) == "Saved"
    finally:
        restored.close()

    # The copy of the replaced data opens with the same password.
    (tmp_path / "live.pre-restore.sqlcipher").replace(tmp_path / "live.db")
    replaced = reopen(tmp_path)
    try:
        assert item_name(replaced) == "Later"
    finally:
        replaced.close()


@pytest.mark.parametrize(
    ("refused", "live", "kept_name"),
    [
        ("live.db", "Later", None),
        ("live.pre-restore.sqlcipher", "Saved", "Later"),
    ],
)
def test_a_refused_rename_never_loses_the_replaced_data(
    manager, tmp_path, monkeypatch, refused, live, kept_name
):
    backup = manager.create_encrypted_backup(tmp_path / "copy.sedbbackup")
    kept = tmp_path / "live.pre-restore.sqlcipher"
    kept.write_bytes(b"data replaced by an earlier restore")
    rename_item(manager, "Later")
    replace_file = os.replace

    def refuse_live(source, target):
        if Path(target).name == refused:
            raise PermissionError("Injected")
        replace_file(source, target)

    monkeypatch.setattr(os, "replace", refuse_live)
    with contextlib.suppress(PermissionError):
        manager.restore_encrypted_backup(backup.path, "password")
    monkeypatch.undo()
    # Whatever could not be moved, the copy from the restore before is still here.
    assert kept.read_bytes() == b"data replaced by an earlier restore"

    after = reopen(tmp_path)
    try:
        assert item_name(after) == live
    finally:
        after.close()
    assert files_beside(tmp_path) == {"live.pre-restore.sqlcipher"}
    if kept_name is not None:
        # The next start finished the job.
        kept.replace(tmp_path / "live.db")
        replaced = reopen(tmp_path)
        try:
            assert item_name(replaced) == kept_name
        finally:
            replaced.close()


def test_an_older_unfinished_restore_never_replaces_a_newer_copy(
    manager, tmp_path, monkeypatch
):
    backup = manager.create_encrypted_backup(tmp_path / "copy.sedbbackup")
    rename_item(manager, "First")
    replace_file = os.replace

    def locked(source, target):
        if Path(target).name == "live.pre-restore.sqlcipher":
            raise PermissionError("Injected")
        replace_file(source, target)

    monkeypatch.setattr(os, "replace", locked)
    manager.restore_encrypted_backup(backup.path, "password")
    second = reopen(tmp_path)  # Still locked: "First" stays in its folder.
    monkeypatch.undo()
    rename_item(second, "Second")
    second.restore_encrypted_backup(backup.path, "password")
    reopen(tmp_path).close()

    assert files_beside(tmp_path) == {"live.pre-restore.sqlcipher"}
    (tmp_path / "live.pre-restore.sqlcipher").replace(tmp_path / "live.db")
    kept = reopen(tmp_path)
    try:
        assert item_name(kept) == "Second"
    finally:
        kept.close()


def test_data_moved_away_by_an_interrupted_4_10_restore_is_found_again(
    manager, tmp_path
):
    rename_item(manager, "Later")
    manager.close()
    (tmp_path / "live.db").replace(tmp_path / "live.pre-restore.sqlcipher")
    (tmp_path / "live.restore.json").write_text("{}")
    (tmp_path / "live.restore.staged").write_bytes(b"staged")

    reopened = reopen(tmp_path)
    try:
        assert item_name(reopened) == "Later"
    finally:
        reopened.close()
    assert not files_beside(tmp_path)


@pytest.mark.parametrize(
    ("password", "archive", "message"),
    [
        ("wrong-password", None, "does not open the backup"),
        ("password", b"not a backup", "not a Silver Estimate backup"),
    ],
)
def test_refused_restore_changes_nothing(manager, tmp_path, password, archive, message):
    path = tmp_path / "copy.sedbbackup"
    manager.create_encrypted_backup(path)
    if archive is not None:
        path.write_bytes(archive)
    rename_item(manager, "Later")
    with pytest.raises(StorageMetadataError, match=message):
        manager.restore_encrypted_backup(path, password)
    assert item_name(manager) == "Later"
    assert not files_beside(tmp_path) - {"live.db-wal", "live.db-shm"}


def test_restore_never_leaves_a_log_that_could_replay_over_it(manager, tmp_path):
    backup = manager.create_encrypted_backup(tmp_path / "copy.sedbbackup")
    rename_item(manager, "Later")
    # Another open session keeps the write-ahead log from being folded in.
    other, _ = manager._broker.open_writer()
    other.execute("BEGIN")
    other.execute("SELECT * FROM items").fetchone()
    rename_item(manager, "Last")
    try:
        with pytest.raises(StorageMetadataError, match="still in use"):
            manager.restore_encrypted_backup(backup.path, "password")
    finally:
        other.close()
    unchanged = reopen(tmp_path)
    try:
        assert item_name(unchanged) == "Last"
    finally:
        unchanged.close()


KILLED_RESTORE = """
import os, sys
from silverestimate.persistence.database_manager import DatabaseManager

path, backup, stop_at = sys.argv[1], sys.argv[2], int(sys.argv[3])
db = DatabaseManager(path, "password", device_secret=b"S" * 32)
db.conn.execute("UPDATE items SET name='Later' WHERE code='A'")
db.conn.commit()
real_replace, calls = os.replace, []

def replace(source, target):
    calls.append(target)
    if len(calls) == stop_at:
        os._exit(9)
    real_replace(source, target)

os.replace = replace
db.restore_encrypted_backup(backup, "password")
os._exit(9)
"""


@pytest.mark.parametrize(
    ("stop_at", "expected"),
    [(1, "Later"), (2, "Saved"), (99, "Saved")],
    ids=["before-swap", "after-swap", "finished"],
)
def test_killed_restore_leaves_old_or_restored_data_never_a_mix(
    manager, tmp_path, stop_at, expected
):
    backup = manager.create_encrypted_backup(tmp_path / "copy.sedbbackup")
    manager.close()
    killed = subprocess.run(
        [
            sys.executable,
            "-c",
            KILLED_RESTORE,
            str(tmp_path / "live.db"),
            str(backup.path),
            str(stop_at),
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert killed.returncode == 9, killed.stderr
    reopened = reopen(tmp_path)
    try:
        assert item_name(reopened) == expected
        assert not list(tmp_path.glob(".silverestimate-restore-*"))
    finally:
        reopened.close()
    replaced = tmp_path / "live.pre-restore.sqlcipher"
    assert replaced.exists() is (expected == "Saved")


def test_backup_does_not_commit_or_include_pending_writer_changes(manager, tmp_path):
    import zipfile

    manager.conn.execute("UPDATE items SET name='Unsaved' WHERE code='A'")
    with ThreadPoolExecutor(max_workers=1) as pool:
        backup = pool.submit(
            manager.create_encrypted_backup, tmp_path / "copy.sedbbackup"
        ).result(timeout=10)
    assert manager.conn.in_transaction
    with zipfile.ZipFile(backup.path) as archive:
        archive.extract("database.sqlcipher", tmp_path / "inspect")
    broker = SqlCipherConnectionBroker(
        tmp_path / "inspect" / "database.sqlcipher",
        manager.key,
        database_salt=manager.database_salt,
    )
    copied, _ = broker.open_writer()
    try:
        assert copied.execute("SELECT name FROM items").fetchone()[0] == "Saved"
    finally:
        copied.close()
        manager.conn.rollback()
