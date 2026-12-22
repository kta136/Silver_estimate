"""Independent settings page for the DDA public live-rate transport."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from silverestimate.infrastructure.settings import (
    SettingsKey,
    SettingsStore,
    as_settings_store,
)


@dataclass(frozen=True)
class LiveRateSettingsState:
    visible: bool = True


class LiveRatesSettingsPage(QWidget):
    """Own live-rate controls and persistence."""

    changed = Signal()
    refresh_requested = Signal()

    def __init__(self, settings: SettingsStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = as_settings_store(settings)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        title = QLabel("Live Rates")
        title.setObjectName("SettingsTitleLabel")
        layout.addWidget(title)
        group = QGroupBox("Current rate")
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(16, 16, 16, 16)
        group_layout.setSpacing(12)
        form = QFormLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(12)

        self.rate_value = QLabel("Not updated")
        self.rate_value.setObjectName("SettingsValueLabel")
        self.rate_status = QLabel("Waiting for connection")
        form.addRow("Provider", QLabel("DDA Agra Mohar"))
        form.addRow("Silver rate", self.rate_value)
        form.addRow("Status", self.rate_status)
        group_layout.addLayout(form)
        refresh_row = QHBoxLayout()
        self.refresh_button = QPushButton("Refresh Now")
        self.refresh_button.setToolTip("Fetch the latest live silver rate now")
        self.refresh_button.clicked.connect(self.refresh_requested.emit)
        refresh_row.addWidget(self.refresh_button)
        refresh_row.addStretch()
        group_layout.addLayout(refresh_row)
        layout.addWidget(group)

        state = self.load_state()
        options = QGroupBox("Options")
        options_layout = QVBoxLayout(options)
        options_layout.setContentsMargins(16, 16, 16, 16)
        options_layout.setSpacing(10)
        self.live_enabled_checkbox = QCheckBox(
            "Show the live rate on the estimate screen"
        )
        self.live_enabled_checkbox.setChecked(state.visible)
        options_layout.addWidget(self.live_enabled_checkbox)
        layout.addWidget(options)

        hint = QLabel(
            "Uses the public customer finalRate for item ID "
            "cmomws5tw000004i5k5t6yrnw. SSE is primary; anonymous HTTPS polls "
            "every 10 seconds only while disconnected."
        )
        hint.setObjectName("SettingsMutedDescription")
        hint.setWordWrap(True)
        # A disclosure arrow, not a full-width button, for the rarely needed
        # connection details.
        technical = QToolButton()
        technical.setText("Technical details")
        technical.setCheckable(True)
        technical.setAutoRaise(True)
        technical.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        technical.setArrowType(Qt.ArrowType.RightArrow)
        technical.setStyleSheet(
            "QToolButton { border: none; background: transparent; }"
        )

        def show_details(visible: bool) -> None:
            hint.setVisible(visible)
            technical.setArrowType(
                Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow
            )

        technical.toggled.connect(show_details)
        self.technical_button = technical
        self.technical_details = hint
        hint.hide()
        layout.addWidget(technical, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(hint)
        layout.addStretch()

        self.live_enabled_checkbox.toggled.connect(self.changed.emit)

    def set_rate_status(self, value: str, status: str) -> None:
        self.rate_value.setText(value)
        self.rate_status.setText(status)

    def load_state(self) -> LiveRateSettingsState:
        return LiveRateSettingsState(
            visible=self._settings.get_bool(SettingsKey.RATES_LIVE_ENABLED, True)
        )

    def state(self) -> LiveRateSettingsState:
        return LiveRateSettingsState(visible=self.live_enabled_checkbox.isChecked())

    def restore_defaults(self) -> None:
        self.live_enabled_checkbox.setChecked(True)

    def save(self) -> LiveRateSettingsState:
        state = self.state()
        self._settings.set(SettingsKey.RATES_LIVE_ENABLED, state.visible)
        return state


__all__ = ["LiveRateSettingsState", "LiveRatesSettingsPage"]
