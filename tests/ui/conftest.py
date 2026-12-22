from types import SimpleNamespace

import pytest

from silverestimate.domain.estimate_save import EstimateSaveResult
from silverestimate.persistence.database_manager import DatabaseManager
from silverestimate.ui.estimate_entry import EstimateEntryWidget


@pytest.fixture
def fake_db():
    class Database:
        generate_calls = 0

        def generate_voucher_no(self):
            self.generate_calls += 1
            return "TEST123"

        def get_item_by_code(self, code):
            return {"wage_type": "WT", "wage_rate": 10}

    return Database()


class _TolerantDatabase:
    """A minimal test database, completed with the estimate calls it leaves out."""

    def __init__(self, db):
        self.db = db

    def __getattr__(self, name):
        return getattr(self.db, name)

    def _call(self, name, default, *args, **kwargs):
        method = getattr(self.db, name, None)
        return method(*args, **kwargs) if callable(method) else default

    def get_estimate_by_voucher(self, voucher_no):
        return self._call("get_estimate_by_voucher", None, voucher_no)

    def get_items_by_codes(self, codes):
        return {
            str(code or "").strip().upper(): item
            for code in codes
            if (item := self.db.get_item_by_code(code)) is not None
        }

    def estimate_exists(self, voucher_no):
        return self._call("estimate_exists", False, voucher_no)

    def save_estimate_atomic(self, *args, **kwargs):
        return self._call("save_estimate_atomic", EstimateSaveResult(), *args, **kwargs)

    def delete_single_estimate(self, voucher_no):
        self._call("delete_single_estimate", None, voucher_no)


@pytest.fixture
def make_estimate_widget(qtbot, settings_stub):
    """Build independent estimate widgets and give pytest-qt ownership of them."""

    def make(db_manager, *, enable_draft_recovery=False):
        host = SimpleNamespace(
            show_silver_bars=lambda: None,
        )
        if not isinstance(db_manager, DatabaseManager):
            db_manager = _TolerantDatabase(db_manager)
        widget = EstimateEntryWidget(db_manager, host)
        if widget.draft_recovery is not None and not enable_draft_recovery:
            # Autosave scheduling belongs to recovery tests, not unrelated widget tests.
            widget.draft_recovery._started = True
        qtbot.addWidget(
            widget,
            # Teardown must not prompt after committing an unfinished cell editor.
            # Individual tests exercise confirm_exit before this cleanup runs.
            before_close_func=lambda widget: setattr(
                widget, "confirm_exit", lambda: True
            ),
        )
        widget.table_controller.fill_from_code = lambda row, code: False
        return widget

    return make
