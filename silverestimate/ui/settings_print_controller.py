from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from PySide6.QtPrintSupport import QPrinterInfo
from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QSpinBox

from silverestimate.infrastructure.settings import (
    SettingsKey,
    SettingsStore,
    as_settings_store,
)
from silverestimate.ui.print_page_settings import (
    DEFAULT_ORIENTATION,
    DEFAULT_PAGE_SIZE,
    DEFAULT_PREVIEW_ZOOM,
    DEFAULT_PRINT_MARGINS,
    load_print_page_settings,
    save_print_page_settings,
    serialize_margins,
)
from silverestimate.ui.print_page_settings import (
    SUPPORTED_ORIENTATIONS as SUPPORTED_ORIENTATIONS,
)

LOGGER = logging.getLogger(__name__)

# Saved together: a paper name means nothing without its own dimensions.
_PAGE_SIZE_FIELDS = ("page_size", "page_size_name", "page_width_mm", "page_height_mm")


@dataclass(frozen=True)
class PrintSettingsState:
    margins: tuple[int, int, int, int] = DEFAULT_PRINT_MARGINS
    preview_zoom: float = DEFAULT_PREVIEW_ZOOM
    default_printer: str = ""
    page_size: str = DEFAULT_PAGE_SIZE
    page_size_name: str = DEFAULT_PAGE_SIZE
    page_width_mm: float = 0.0
    page_height_mm: float = 0.0
    orientation: str = DEFAULT_ORIENTATION


@dataclass(frozen=True)
class PrintSettingsWidgets:
    margin_left_spin: QSpinBox
    margin_top_spin: QSpinBox
    margin_right_spin: QSpinBox
    margin_bottom_spin: QSpinBox
    preview_zoom_spin: QDoubleSpinBox
    printer_combo: QComboBox
    page_size_combo: QComboBox
    orientation_combo: QComboBox


class SettingsPrintController:
    """Owns print-settings persistence and widget synchronization."""

    def __init__(self, settings: SettingsStore):
        self._settings = as_settings_store(settings)
        self._shown_state: PrintSettingsState | None = None

    def load_state(self) -> PrintSettingsState:
        page_settings = load_print_page_settings(self._settings)
        preview_zoom = self._load_preview_zoom()
        return PrintSettingsState(
            margins=page_settings.margins,
            preview_zoom=preview_zoom,
            default_printer=page_settings.default_printer,
            page_size=page_settings.page_size,
            page_size_name=page_settings.page_size_name,
            page_width_mm=page_settings.page_width_mm,
            page_height_mm=page_settings.page_height_mm,
            orientation=page_settings.orientation,
        )

    def load_to_ui(self, widgets: PrintSettingsWidgets) -> PrintSettingsState:
        state = self.load_state()
        widgets.margin_left_spin.setValue(state.margins[0])
        widgets.margin_top_spin.setValue(state.margins[1])
        widgets.margin_right_spin.setValue(state.margins[2])
        widgets.margin_bottom_spin.setValue(state.margins[3])
        widgets.preview_zoom_spin.setValue(state.preview_zoom)

        idx_printer = widgets.printer_combo.findData(state.default_printer)
        if idx_printer < 0:
            # Keep a disconnected printer selected, so saving does not lose it.
            widgets.printer_combo.addItem(
                f"{state.default_printer} (not available)", state.default_printer
            )
            idx_printer = widgets.printer_combo.count() - 1
        widgets.printer_combo.setCurrentIndex(idx_printer)

        idx_page_size = widgets.page_size_combo.findText(state.page_size)
        if idx_page_size < 0 and state.page_width_mm > 0 and state.page_height_mm > 0:
            widgets.page_size_combo.addItem(
                state.page_size,
                {
                    "page_size_name": state.page_size_name,
                    "page_width_mm": state.page_width_mm,
                    "page_height_mm": state.page_height_mm,
                },
            )
            idx_page_size = widgets.page_size_combo.findText(state.page_size)
        if idx_page_size >= 0:
            widgets.page_size_combo.setCurrentIndex(idx_page_size)

        idx_orientation = widgets.orientation_combo.findText(state.orientation)
        if idx_orientation >= 0:
            widgets.orientation_combo.setCurrentIndex(idx_orientation)

        self._shown_state = self.state_from_ui(widgets)
        return state

    def save_from_ui(self, widgets: PrintSettingsWidgets) -> PrintSettingsState:
        """Save only what differs from the values the page was showing."""
        state = self.state_from_ui(widgets)
        shown = self._shown_state
        changed = {
            name: getattr(state, name)
            for name in ("margins", "default_printer", "orientation")
            if shown is None or getattr(state, name) != getattr(shown, name)
        }
        if shown is None or state.page_size != shown.page_size:
            changed |= {name: getattr(state, name) for name in _PAGE_SIZE_FIELDS}
        if changed:
            save_print_page_settings(
                self._settings,
                replace(load_print_page_settings(self._settings), **changed),
            )
        if shown is None or state.preview_zoom != shown.preview_zoom:
            self._settings.set(SettingsKey.PRINT_PREVIEW_ZOOM, state.preview_zoom)
        self._shown_state = state
        return state

    def state_from_ui(self, widgets: PrintSettingsWidgets) -> PrintSettingsState:
        printer_data = widgets.printer_combo.currentData()
        if printer_data is None:
            default_printer = widgets.printer_combo.currentText().strip()
            if default_printer == "System default":
                default_printer = ""
        else:
            default_printer = str(printer_data).strip()

        page_size = widgets.page_size_combo.currentText() or DEFAULT_PAGE_SIZE
        page_size_data = widgets.page_size_combo.currentData()
        page_size_name = page_size
        page_width_mm = 0.0
        page_height_mm = 0.0
        if isinstance(page_size_data, dict):
            page_size_name = str(page_size_data.get("page_size_name") or page_size)
            page_width_mm = float(page_size_data.get("page_width_mm") or 0.0)
            page_height_mm = float(page_size_data.get("page_height_mm") or 0.0)

        state = PrintSettingsState(
            margins=(
                widgets.margin_left_spin.value(),
                widgets.margin_top_spin.value(),
                widgets.margin_right_spin.value(),
                widgets.margin_bottom_spin.value(),
            ),
            preview_zoom=float(widgets.preview_zoom_spin.value()),
            default_printer=default_printer,
            page_size=page_size,
            page_size_name=page_size_name,
            page_width_mm=page_width_mm,
            page_height_mm=page_height_mm,
            orientation=widgets.orientation_combo.currentText() or DEFAULT_ORIENTATION,
        )
        self.validate_state(state)
        return state

    @staticmethod
    def validate_state(state: PrintSettingsState) -> None:
        if len(state.margins) != 4 or any(
            margin < 0 or margin > 50 for margin in state.margins
        ):
            raise ValueError("Print margins must be between 0 and 50 mm.")
        if not 0.1 <= state.preview_zoom <= 5.0:
            raise ValueError("Print preview zoom must be between 0.1 and 5.0.")
        if not state.page_size.strip():
            raise ValueError("Print page size cannot be empty.")
        if state.orientation not in SUPPORTED_ORIENTATIONS:
            raise ValueError("Print orientation is invalid.")

    def apply_defaults_to_ui(self, widgets: PrintSettingsWidgets) -> PrintSettingsState:
        state = PrintSettingsState()
        widgets.margin_left_spin.setValue(state.margins[0])
        widgets.margin_top_spin.setValue(state.margins[1])
        widgets.margin_right_spin.setValue(state.margins[2])
        widgets.margin_bottom_spin.setValue(state.margins[3])
        widgets.preview_zoom_spin.setValue(state.preview_zoom)
        idx_printer = widgets.printer_combo.findData("")
        if idx_printer >= 0:
            widgets.printer_combo.setCurrentIndex(idx_printer)

        idx_page_size = widgets.page_size_combo.findText(state.page_size)
        if idx_page_size >= 0:
            widgets.page_size_combo.setCurrentIndex(idx_page_size)

        idx_orientation = widgets.orientation_combo.findText(state.orientation)
        if idx_orientation >= 0:
            widgets.orientation_combo.setCurrentIndex(idx_orientation)

        return state

    def refresh_printer_list(self, combo: QComboBox) -> None:
        try:
            combo.clear()
            combo.addItem("System default", "")
            printers = QPrinterInfo.availablePrinters()
            names = [printer.printerName() for printer in printers] if printers else []
            for name in sorted(names, key=lambda value: value.lower()):
                combo.addItem(name, name)
        except Exception as exc:
            LOGGER.warning("Failed to read printers: %s", exc)

    @staticmethod
    def serialize_margins(margins: tuple[int, int, int, int]) -> str:
        return serialize_margins(margins)

    def _load_preview_zoom(self) -> float:
        return self._settings.get_float(
            SettingsKey.PRINT_PREVIEW_ZOOM,
            DEFAULT_PREVIEW_ZOOM,
            minimum=0.1,
            maximum=5.0,
        )
