import pytest
from PySide6.QtGui import QFont

from silverestimate.ui.custom_font_dialog import CustomFontDialog


def test_custom_font_dialog_returns_selected_font(qtbot):
    initial = QFont("Arial", 10)
    dialog = CustomFontDialog(initial_font=initial)
    qtbot.addWidget(dialog)
    try:
        assert dialog.minimumWidth() == 420
        assert dialog.font_combo.objectName() == "CustomFontFamilyCombo"
        assert dialog.size_spinbox.objectName() == "CustomFontSizeSpin"
        assert dialog.size_spinbox.maximumWidth() <= 130
        assert dialog.preview_label.minimumHeight() >= 96
        assert "RING001" in dialog.preview_label.text()
        assert "Grand Total" in dialog.preview_label.text()
        assert "QDialogButtonBox QPushButton" in dialog.styleSheet()
        dialog.size_spinbox.setValue(11.5)
        dialog.bold_checkbox.setChecked(True)

        selected = dialog.get_selected_font()

        assert selected.pointSize() == 12
        assert selected.pointSizeF() == pytest.approx(11.5)
        assert selected.bold() is True
    finally:
        dialog.deleteLater()


def test_print_font_size_stops_where_a_report_still_fits(qtbot):
    dialog = CustomFontDialog(initial_font=QFont("Arial", 10))
    qtbot.addWidget(dialog)

    dialog.size_spinbox.setValue(60)

    assert dialog.get_selected_font().pointSizeF() == pytest.approx(20)
