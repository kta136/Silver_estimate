"""Which saved estimate an entry may change, move, or delete."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from silverestimate.domain.estimate_models import EstimateLineCategory
from silverestimate.persistence.errors import RefusedError
from silverestimate.persistence.voucher_deletion_repository import (
    VoucherDeletionRepository,
)
from silverestimate.ui import estimate_draft_recovery as recovery_module
from silverestimate.ui import estimate_entry_workflow_controller as workflow_module
from silverestimate.ui.estimate_history import EstimateHistoryDialog
from tests.ui.test_history_safeguards import _bars_for, _draft, history_db

__all__ = ["history_db"]


@pytest.fixture
def warnings(monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: shown.append(a[1:]))
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: shown.append(a[1:]))
    return shown


def _enter(widget, number, *, note="", bar=False):
    """Type a new entry under ``number`` without opening anything."""
    _draft(widget)
    if bar:
        row = widget.item_table.get_all_rows()[0]
        bar_row = replace(
            row, code="BAR", category=EstimateLineCategory.SILVER_BAR, line_key=""
        )
        widget.item_table.replace_all_rows([row, bar_row])
    widget.voucher_edit.setText(number)
    widget.note_edit.setText(note)


def _save(widget):
    return widget.workflow_controller.save_estimate(continue_editing=True)


def _saved(widget, number, **entry):
    _enter(widget, number, **entry)
    assert _save(widget)


def _note(db, number):
    return db.get_estimate_by_voucher(number)["header"]["note"]


@pytest.mark.parametrize("choice", ["Save as 6", "Go Back"])
def test_a_new_entry_never_replaces_a_saved_estimate(
    history_db, make_estimate_widget, confirmations, choice
):
    first = make_estimate_widget(history_db)
    _saved(first, "5", note="First")
    before = history_db.get_estimate_by_voucher("5")

    widget = make_estimate_widget(history_db)
    _enter(widget, "5", note="Second")
    confirmations.answer(choice)

    assert _save(widget) is (choice != "Go Back")
    assert "Estimate 5 already exists." in confirmations.shown[0]
    assert history_db.get_estimate_by_voucher("5") == before
    if choice == "Go Back":
        assert history_db.get_estimate_by_voucher("6") is None
        assert widget.has_unsaved_changes()
        assert widget.voucher_edit.text() == "5"
    else:
        assert _note(history_db, "6") == "Second"
        assert widget.open_voucher_no == "6"


def test_an_entry_without_a_number_is_not_saved_under_the_one_to_open(
    history_db, make_estimate_widget, confirmations, warnings
):
    widget = make_estimate_widget(history_db)
    _enter(widget, "", note="Not number nine")
    # As after a failed look for the next number, and then one typed to open it.
    widget.set_voucher_number("")
    widget.voucher_edit.setText("9")
    confirmations.answer("Save")

    widget.safe_load_estimate()

    assert [title for title, _text in warnings] == ["Voucher Number Needed"]
    assert not history_db.estimate_exists("9")
    assert widget.voucher_edit.text() == ""
    assert widget.note_edit.text() == "Not number nine"
    assert widget.has_unsaved_changes()


def test_saving_an_opened_estimate_again_does_not_ask(
    history_db, make_estimate_widget, confirmations
):
    widget = make_estimate_widget(history_db)
    _saved(widget, "5", note="First")
    widget.note_edit.setText("Edited")
    assert _save(widget)
    assert _note(history_db, "5") == "Edited"
    assert confirmations.shown == []


@pytest.mark.parametrize("issued", [False, True])
def test_a_changed_number_moves_the_estimate_and_its_bars(
    history_db, make_estimate_widget, confirmations, issued
):
    db = history_db
    widget = make_estimate_widget(db)
    _saved(widget, "5", bar=True)
    bar = dict(_bars_for(db, "5")[0])
    if issued:
        assert db.add_bars_to_list([bar["bar_id"]])
        db.conn.execute("UPDATE silver_bar_lists SET issued_date = '2026-09-07'")
        db.conn.execute("UPDATE silver_bars SET status = 'Issued'")
        db.conn.commit()

    widget.voucher_edit.setText("900")
    confirmations.answer("Go Back", "Change Number")
    assert not _save(widget)
    assert db.get_estimate_by_voucher("900") is None
    assert _save(widget)

    assert db.get_estimate_by_voucher("5") is None
    assert len(db.get_estimate_by_voucher("900")["items"]) == 2
    bars = db.conn.execute(
        "SELECT bar_id, estimate_voucher_no FROM silver_bars"
    ).fetchall()
    assert [tuple(row) for row in bars] == [(bar["bar_id"], "900")]
    assert widget.open_voucher_no == "900"
    assert not db.conn.execute("PRAGMA foreign_key_check").fetchall()


def test_an_opened_estimate_cannot_take_a_used_number(
    history_db, make_estimate_widget, warnings
):
    other = make_estimate_widget(history_db)
    _saved(other, "7", note="Other")
    widget = make_estimate_widget(history_db)
    _saved(widget, "5", note="Mine")
    widget.voucher_edit.setText("7")
    assert not _save(widget)
    assert warnings[0][0] == "Number Already Used"
    assert _note(history_db, "7") == "Other"
    assert _note(history_db, "5") == "Mine"


def test_a_failed_move_leaves_the_estimate_where_it_was(
    history_db, make_estimate_widget, confirmations, warnings
):
    db = history_db
    widget = make_estimate_widget(db)
    _saved(widget, "5", bar=True)
    before = db.get_estimate_by_voucher("5")
    db.conn.execute(
        "CREATE TRIGGER fail_move BEFORE INSERT ON estimate_items "
        "BEGIN SELECT RAISE(ABORT, 'Injected'); END"
    )
    widget.voucher_edit.setText("900")
    confirmations.answer("Change Number")
    assert not _save(widget)
    assert warnings[0][0] == "Estimate Not Saved"
    assert db.get_estimate_by_voucher("5") == before
    assert db.get_estimate_by_voucher("900") is None
    assert len(_bars_for(db, "5")) == 1


def test_the_store_refuses_a_bar_that_belongs_to_another_estimate(
    history_db, make_estimate_widget
):
    db = history_db
    widget = make_estimate_widget(db)
    _saved(widget, "5", bar=True)
    copied = [
        dict(item, code=item["item_code"], name=item["item_name"])
        for item in db.get_estimate_by_voucher("5")["items"]
        if item["is_silver_bar"]
    ]
    with pytest.raises(RefusedError, match="already in stock from estimate 5"):
        db.save_estimate_atomic("6", "2026-09-05", 75, [], copied, {})
    assert db.get_estimate_by_voucher("6") is None


def test_delete_removes_the_open_estimate_not_the_typed_number(
    history_db, make_estimate_widget, monkeypatch
):
    other = make_estimate_widget(history_db)
    _saved(other, "7")
    widget = make_estimate_widget(history_db)
    _saved(widget, "5")
    widget.voucher_edit.setText("7")
    asked = []
    monkeypatch.setattr(
        workflow_module,
        "confirm_estimate_deletion",
        lambda _parent, number, _summary: asked.append(number) or True,
    )
    widget.workflow_controller.delete_current_estimate()
    assert asked == ["5"]
    assert history_db.get_estimate_by_voucher("5") is None
    assert history_db.get_estimate_by_voucher("7") is not None


def test_a_preview_under_another_number_is_not_called_saved(
    history_db, make_estimate_widget
):
    widget = make_estimate_widget(history_db)
    _saved(widget, "5")
    build = widget.workflow_controller._build_current_estimate_preview_data
    assert build("5")["_preview_state"] == "Saved estimate"
    widget._unsaved_changes = False
    widget.voucher_edit.blockSignals(True)
    widget.voucher_edit.setText("7")
    assert build("7")["_preview_state"] == "Unsaved draft"


@pytest.mark.parametrize("edited", [False, True])
def test_an_estimate_deleted_in_history_cannot_come_back_unnoticed(
    history_db, make_estimate_widget, monkeypatch, edited
):
    widget = make_estimate_widget(history_db)
    _saved(widget, "5", note="Open")
    if edited:
        widget.note_edit.setText("Edited")
        widget._set_unsaved(True)

    def delete_and_close(dialog):
        history_db.delete_single_estimate("5")
        dialog.deleted_vouchers.add("5")
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(EstimateHistoryDialog, "exec", delete_and_close)
    assert widget.workflow_controller.open_history_dialog() is None

    assert widget.open_voucher_no is None
    assert not widget.delete_estimate_button.isEnabled()
    assert widget.note_edit.text() == ("Edited" if edited else "")
    assert widget.has_unsaved_changes() is edited
    assert history_db.get_estimate_by_voucher("5") is None


@pytest.mark.parametrize("choice", ["Save as New", "Go Back"])
def test_saving_an_estimate_that_no_longer_exists_asks(
    history_db, make_estimate_widget, confirmations, choice
):
    widget = make_estimate_widget(history_db)
    _saved(widget, "5", bar=True)
    history_db.delete_single_estimate("5")
    widget.note_edit.setText("Edited")
    confirmations.answer(choice)
    assert _save(widget) is (choice == "Save as New")
    saved = history_db.get_estimate_by_voucher("5")
    assert (saved is not None) is (choice == "Save as New")
    assert len(_bars_for(history_db, "5")) == (1 if saved else 0)


def test_a_kept_draft_survives_saving_a_new_estimate_with_its_number(
    history_db, make_estimate_widget, monkeypatch
):
    from silverestimate.ui import estimate_draft_recovery as recovery_module

    source = make_estimate_widget(history_db)
    _enter(source, "1", note="Unfinished")
    assert source.draft_recovery.flush()
    source.draft_recovery.stop()

    widget = make_estimate_widget(history_db)
    monkeypatch.setattr(recovery_module, "choose_recovery", lambda *_: "cancel")
    widget.draft_recovery.offer_recovery()
    _enter(widget, "1", note="Another")
    assert widget.draft_recovery.flush()
    assert _save(widget)

    monkeypatch.setattr(recovery_module, "choose_recovery", lambda *_: "restore")
    widget.draft_recovery.offer_recovery()
    assert widget.note_edit.text() == "Unfinished"
    assert widget.open_voucher_no is None
    assert _note(history_db, "1") == "Another"


@pytest.mark.parametrize(
    "since", ["nothing", "saved again", "moved and reused", "deleted"]
)
def test_an_old_recovery_copy_only_updates_the_estimate_it_was_made_from(
    history_db, make_estimate_widget, monkeypatch, confirmations, since
):
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: told.append(a[1]))
    author = make_estimate_widget(history_db)
    _saved(author, "5", note="First")
    author.note_edit.setText("Unfinished")
    author._mark_unsaved()
    assert author.draft_recovery.flush()
    author.draft_recovery.stop()

    later = make_estimate_widget(history_db)
    monkeypatch.setattr(recovery_module, "choose_recovery", lambda *a: "cancel")
    later.draft_recovery.offer_recovery()
    if since == "saved again":
        later.voucher_edit.setText("5")
        later.safe_load_estimate()
        later.note_edit.setText("Newer")
        assert _save(later)
    elif since == "moved and reused":
        later.voucher_edit.setText("5")
        later.safe_load_estimate()
        later.voucher_edit.setText("10")
        confirmations.always("Change Number")
        assert _save(later)
        _saved(make_estimate_widget(history_db), "5", note="Unrelated", bar=True)
    elif since == "deleted":
        history_db.delete_single_estimate("5")
    if since == "moved and reused":
        # Deleting the unrelated estimate 5 leaves the copy alone; rolled back.
        cursor = history_db.conn.execute("BEGIN")
        VoucherDeletionRepository._delete_matching_draft(cursor, {"5"})
        kept = cursor.execute("SELECT COUNT(*) FROM kept_drafts").fetchone()[0]
        history_db.conn.rollback()
        assert kept == 1
    before = history_db.get_estimate_by_voucher("5")
    bars = len(_bars_for(history_db, "5"))

    widget = make_estimate_widget(history_db)
    monkeypatch.setattr(recovery_module, "choose_recovery", lambda *a: "restore")
    widget.draft_recovery.offer_recovery()
    assert widget.note_edit.text() == "Unfinished"
    if since == "nothing":
        assert widget.open_voucher_no == "5" and told == []
        assert _save(widget)
        assert _note(history_db, "5") == "Unfinished"
        return

    assert widget.open_voucher_no is None
    assert told == ["Opened as a New Estimate"]
    if since == "deleted":
        assert _save(widget)
        assert _note(history_db, "5") == "Unfinished"
        return
    free = widget.presenter.next_voucher_no()
    confirmations.always(f"Save as {free}")
    assert _save(widget)
    assert history_db.get_estimate_by_voucher("5") == before
    assert len(_bars_for(history_db, "5")) == bars
    assert _note(history_db, free) == "Unfinished"
