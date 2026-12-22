"""Reorder flat model rows without changing what Qt selections identify."""

from collections.abc import Callable
from typing import Any, TypeVar

from PySide6.QtCore import QAbstractTableModel

RowT = TypeVar("RowT")


def sort_model_rows(
    model: QAbstractTableModel,
    rows: list[RowT],
    *,
    key: Callable[[RowT], Any],
    reverse: bool,
) -> None:
    ordered = sorted(enumerate(rows), key=lambda pair: key(pair[1]), reverse=reverse)
    model.layoutAboutToBeChanged.emit()
    # Views may create persistent indexes in response to the about-to-change signal.
    previous_indexes = model.persistentIndexList()
    new_positions = {old: new for new, (old, _) in enumerate(ordered)}
    rows[:] = [row for _, row in ordered]
    model.changePersistentIndexList(
        previous_indexes,
        [
            model.index(new_positions[index.row()], index.column())
            for index in previous_indexes
        ],
    )
    model.layoutChanged.emit()
