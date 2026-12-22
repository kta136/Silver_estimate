#!/usr/bin/env python
import sys

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
)

from .shared_screen_theme import build_management_screen_stylesheet
from .themed_controls import ThemedDoubleSpinBox, ThemedFontComboBox
from .window_sizing import resize_to_available_screen

MIN_PRINT_FONT_SIZE = 5.0
# Larger type leaves no room for the table: around 30 pt an A5 page fits nothing.
MAX_PRINT_FONT_SIZE = 20.0


class CustomFontDialog(QDialog):
    """Choose the print font's family, size (in tenths of a point) and weight."""

    fontSelected = Signal(QFont)

    def __init__(self, initial_font=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Print Font")
        self.setMinimumSize(420, 360)
        self.setObjectName("CustomFontDialog")
        self.setStyleSheet(
            build_management_screen_stylesheet(
                root_selector="QDialog#CustomFontDialog",
                card_names=[
                    "CustomFontHeaderCard",
                    "CustomFontSettingsCard",
                    "CustomFontPreviewCard",
                ],
                title_label="CustomFontTitleLabel",
                subtitle_label="CustomFontSubtitleLabel",
                field_label="CustomFontFieldLabel",
                primary_button="CustomFontPrimaryButton",
                secondary_button="CustomFontSecondaryButton",
                input_selectors=["QFontComboBox", "QDoubleSpinBox"],
                extra_rules="""
                QLabel#CustomFontPreviewLabel {
                    color: __TEXT_STRONG__;

                    font-weight: 600;
                }
                QFrame#CustomFontSampleFrame {
                    background-color: __SURFACE_BG__;
                    border: 1px solid __CARD_BORDER__;
                    border-radius: 10px;
                }
                QLabel#CustomFontSampleText {
                    color: __TEXT_STRONG__;
                    font-weight: 600;
                }
                """,
            )
        )
        resize_to_available_screen(
            self,
            preferred_width=520,
            preferred_height=470,
        )

        if initial_font is None:
            initial_font = QApplication.font()  # Default to application font

        # --- Widgets ---
        self.font_combo = ThemedFontComboBox(self)
        self.font_combo.setObjectName("CustomFontFamilyCombo")
        self.font_combo.setMinimumWidth(260)
        self.font_combo.setCurrentFont(initial_font)

        self.size_spinbox = ThemedDoubleSpinBox(self)
        self.size_spinbox.setObjectName("CustomFontSizeSpin")
        self.size_spinbox.setRange(MIN_PRINT_FONT_SIZE, MAX_PRINT_FONT_SIZE)
        self.size_spinbox.setSingleStep(0.5)
        self.size_spinbox.setDecimals(1)  # Allow one decimal place
        self.size_spinbox.setMinimumWidth(110)
        self.size_spinbox.setMaximumWidth(130)
        self.size_spinbox.setValue(initial_font.pointSizeF())

        self.bold_checkbox = QCheckBox("Bold", self)
        self.bold_checkbox.setObjectName("CustomFontBoldCheckbox")
        self.bold_checkbox.setChecked(initial_font.bold())

        self.preview_label = QLabel(
            "Estimate 100\n"
            "RING001  Silver Ring      9.50    8.70\n"
            "Grand Total                         ₹ 2,375",
            self,
        )
        self.preview_label.setObjectName("CustomFontSampleText")
        self.preview_label.setMinimumHeight(96)
        self.preview_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )

        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self.button_box.button(QDialogButtonBox.StandardButton.Ok).setObjectName(
            "CustomFontPrimaryButton"
        )
        self.button_box.button(QDialogButtonBox.StandardButton.Ok).setText("Apply Font")
        self.button_box.button(QDialogButtonBox.StandardButton.Cancel).setObjectName(
            "CustomFontSecondaryButton"
        )

        # --- Layout ---
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        header_card = QFrame(self)
        header_card.setObjectName("CustomFontHeaderCard")
        header_layout = QVBoxLayout(header_card)
        header_layout.setContentsMargins(12, 12, 12, 12)
        header_layout.setSpacing(2)

        title = QLabel("Print Font")
        title.setObjectName("CustomFontTitleLabel")
        header_layout.addWidget(title)

        subtitle = QLabel("Adjust family, size, and weight for printed estimates.")
        subtitle.setObjectName("CustomFontSubtitleLabel")
        subtitle.setWordWrap(True)
        header_layout.addWidget(subtitle)
        layout.addWidget(header_card)

        settings_card = QFrame(self)
        settings_card.setObjectName("CustomFontSettingsCard")
        settings_layout = QVBoxLayout(settings_card)
        settings_layout.setContentsMargins(12, 12, 12, 12)
        settings_layout.setSpacing(10)

        form_layout = QHBoxLayout()
        family_label = QLabel("Font Family")
        family_label.setObjectName("CustomFontFieldLabel")
        form_layout.addWidget(family_label)
        form_layout.addWidget(self.font_combo, 1)  # Stretch font combo
        settings_layout.addLayout(form_layout)

        size_bold_layout = QHBoxLayout()
        size_label = QLabel("Size")
        size_label.setObjectName("CustomFontFieldLabel")
        size_bold_layout.addWidget(size_label)
        size_bold_layout.addWidget(self.size_spinbox)
        size_bold_layout.addStretch(1)
        size_bold_layout.addWidget(self.bold_checkbox)
        settings_layout.addLayout(size_bold_layout)
        layout.addWidget(settings_card)

        preview_card = QFrame(self)
        preview_card.setObjectName("CustomFontPreviewCard")
        preview_layout = QVBoxLayout(preview_card)
        preview_layout.setContentsMargins(12, 12, 12, 12)
        preview_layout.setSpacing(8)
        preview_title = QLabel("Preview")
        preview_title.setObjectName("CustomFontPreviewLabel")
        preview_layout.addWidget(preview_title)
        preview_frame = QFrame(self)
        preview_frame.setObjectName("CustomFontSampleFrame")
        preview_frame_layout = QVBoxLayout(preview_frame)
        preview_frame_layout.setContentsMargins(12, 12, 12, 12)
        preview_frame_layout.addWidget(self.preview_label)
        preview_layout.addWidget(preview_frame)
        layout.addWidget(preview_card)
        layout.addWidget(self.button_box)

        # --- Connections ---
        self.font_combo.currentFontChanged.connect(self.update_preview)
        self.size_spinbox.valueChanged.connect(self.update_preview)
        self.bold_checkbox.stateChanged.connect(self.update_preview)
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)

        # --- Initial Preview ---
        self.update_preview()

    def update_preview(self):
        """Update the preview label font based on current selections."""
        font = self.font_combo.currentFont()
        size = self.size_spinbox.value()
        font.setPointSizeF(size)
        font.setBold(self.bold_checkbox.isChecked())
        self.preview_label.setFont(font)

    def get_selected_font(self):
        """Return the QFont object based on the dialog's settings."""
        font = self.font_combo.currentFont()
        size = self.size_spinbox.value()
        font.setPointSizeF(size)
        font.setBold(self.bold_checkbox.isChecked())
        return font

    def accept(self):
        """Emit the signal and accept the dialog."""
        selected_font = self.get_selected_font()
        self.fontSelected.emit(selected_font)
        super().accept()


# Example usage (for testing)
if __name__ == "__main__":
    app = QApplication(sys.argv)
    dialog = CustomFontDialog()
    if dialog.exec() == QDialog.DialogCode.Accepted:
        font = dialog.get_selected_font()
        import logging

        logging.getLogger(__name__).debug(
            f"Selected Font: {font.family()}, Size: {font.pointSizeF():.1f}pt, Bold: {font.bold()}"
        )
    sys.exit()
