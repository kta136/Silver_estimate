#!/usr/bin/env python
"""Estimate entry table delegates.

A delegate commits what was typed and then says which way the user asked to go.
It never decides the destination, and leaving a cell by mouse asks for nothing.
"""

from PySide6.QtCore import QEvent, QLocale, QRect, Qt, Signal
from PySide6.QtGui import QDoubleValidator, QIntValidator
from PySide6.QtWidgets import QLineEdit, QStyledItemDelegate

from silverestimate.ui import estimate_table_formatting
from silverestimate.ui.numeric_font import numeric_table_font

from .estimate_entry_logic.column_specs import (
    column_uses_blank_zero_editor,
    get_column_spec,
)


class _CellDelegate(QStyledItemDelegate):
    """Turn the keys that finish a cell into one commit and one move."""

    advance_requested = Signal()
    reverse_requested = Signal()

    def can_commit(self, editor: QLineEdit) -> bool:
        return True

    def _finish(self, editor: QLineEdit) -> None:
        self.commitData.emit(editor)
        self.closeEditor.emit(editor, QStyledItemDelegate.EndEditHint.NoHint)

    def eventFilter(self, editor, event):
        if event.type() != QEvent.Type.KeyPress or not isinstance(editor, QLineEdit):
            return super().eventFilter(editor, event)
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
            request = self.advance_requested
        elif key == Qt.Key.Key_Backtab:
            request = self.reverse_requested
        else:
            return super().eventFilter(editor, event)
        if self.can_commit(editor):
            self._finish(editor)
            request.emit()
        return True


class _WholeNumberValidator(QIntValidator):
    def fixup(self, text: str) -> str:
        """Leave the text alone when the cell loses focus."""
        return text


class _DecimalValidator(QDoubleValidator):
    def fixup(self, text: str) -> str:
        """Leave the text alone when the cell loses focus.

        Qt would round an old three-decimal weight here, and the line would then
        be recalculated although nobody had changed it.
        """
        return text


def _typing_locale() -> QLocale:
    """The table's number format without digit grouping, which is only displayed."""
    locale = QLocale(estimate_table_formatting.get_estimate_table_locale())
    locale.setNumberOptions(
        locale.numberOptions() | QLocale.NumberOption.RejectGroupSeparator
    )
    return locale


class NumericDelegate(_CellDelegate):
    """Delegate that validates and normalizes numeric table cell input."""

    # The editor's border, its side padding and a little room for the caret.
    _EDITOR_CHROME = 18

    @staticmethod
    def _style_editor(editor: QLineEdit) -> None:
        editor.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        editor.setClearButtonEnabled(False)
        editor.setFont(numeric_table_font(editor.font()))

    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        self._style_editor(editor)
        col = index.column()
        locale = _typing_locale()
        spec = get_column_spec(col)
        validator: QIntValidator | QDoubleValidator

        if spec is not None and spec.precision == 0:
            validator = _WholeNumberValidator(0, 999999, editor)
            validator.setLocale(locale)
            editor.setValidator(validator)
        elif spec is not None and spec.precision is not None:
            validator = _DecimalValidator(0.0, 999999.999, spec.precision, editor)
            validator.setNotation(QDoubleValidator.Notation.StandardNotation)
            validator.setLocale(locale)
            editor.setValidator(validator)
        else:
            return editor

        editor.installEventFilter(self)
        editor.textChanged.connect(lambda _text, line=editor: self._fit_editor(line))
        return editor

    def setEditorData(self, editor, index):
        if not isinstance(editor, QLineEdit):
            super().setEditorData(editor, index)
            return

        value = index.model().data(index, Qt.ItemDataRole.EditRole)
        col = index.column()
        if column_uses_blank_zero_editor(col):
            try:
                if value is not None and float(value) == 0.0:
                    display_text = ""
                else:
                    display_text = str(value) if value is not None else ""
            except ValueError, TypeError:
                display_text = str(value) if value is not None else ""
        else:
            display_text = str(value) if value is not None else ""

        editor.setText(display_text)
        editor.setProperty("openedWith", display_text)
        editor.selectAll()

    def setModelData(self, editor, model, index):
        if not isinstance(editor, QLineEdit):
            super().setModelData(editor, model, index)
            return

        col = index.column()
        value = editor.text().strip()
        locale = _typing_locale()
        spec = get_column_spec(col)

        if value == editor.property("openedWith"):
            return
        if not value:
            # Weights show zero as blank; elsewhere an emptied cell keeps its value.
            if column_uses_blank_zero_editor(col):
                model.setData(index, 0.0, Qt.ItemDataRole.EditRole)
            return
        # Read the text by the same rules that allowed it to be typed. Text that
        # is not a number changes nothing.
        number: int | float
        if spec is not None and spec.precision == 0:
            number, ok = locale.toInt(value)
        else:
            number, ok = locale.toDouble(value)
        if ok:
            model.setData(index, number, Qt.ItemDataRole.EditRole)

    def updateEditorGeometry(self, editor, option, index):
        if isinstance(editor, QLineEdit):
            editor.setProperty("cellRect", QRect(option.rect))
            self._fit_editor(editor)
        else:
            super().updateEditorGeometry(editor, option, index)

    def _fit_editor(self, editor: QLineEdit) -> None:
        """Keep every typed digit in view.

        Numbers are right aligned, so an editor that outgrows a narrow cell
        reaches out to the left, over its neighbour, rather than scrolling
        the leading digit out of sight (1239.567 must not read 239.567).
        """
        cell = editor.property("cellRect")
        if not isinstance(cell, QRect):
            return
        needed = editor.fontMetrics().horizontalAdvance(editor.text())
        width = max(cell.width(), needed + self._EDITOR_CHROME)
        left = max(0, cell.right() + 1 - width)
        editor.setGeometry(left, cell.y(), cell.right() + 1 - left, cell.height())

    def can_commit(self, editor: QLineEdit) -> bool:
        """Blank, a finished number, or an old value finer than can be typed now."""
        text = editor.text().strip()
        return (
            not text
            or text == editor.property("openedWith")
            or editor.hasAcceptableInput()
        )

    def eventFilter(self, editor, event):
        if (
            event.type() == QEvent.Type.FocusOut
            and event.reason() != Qt.FocusReason.PopupFocusReason
            and isinstance(editor, QLineEdit)
            and not editor.text().strip()
        ):
            # Qt keeps only finished numbers here; a cleared weight means zero.
            self.commitData.emit(editor)
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(editor, QLineEdit)
            and event.key() == Qt.Key.Key_Backspace
            and editor.text() == ""
        ):
            self._finish(editor)
            self.reverse_requested.emit()
            return True
        return super().eventFilter(editor, event)


class CodeDelegate(_CellDelegate):
    """Delegate that normalizes code edits."""

    @staticmethod
    def _normalize_code(value) -> str:
        return str(value or "").strip().upper()

    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        editor.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        editor.installEventFilter(self)
        return editor

    def setEditorData(self, editor, index):
        if not isinstance(editor, QLineEdit):
            super().setEditorData(editor, index)
            return

        value = index.model().data(index, Qt.ItemDataRole.EditRole)
        text = str(value) if value is not None else ""
        editor.setText(text)
        editor.selectAll()

    def setModelData(self, editor, model, index):
        if not isinstance(editor, QLineEdit):
            super().setModelData(editor, model, index)
            return

        model.setData(
            index, self._normalize_code(editor.text()), Qt.ItemDataRole.EditRole
        )
