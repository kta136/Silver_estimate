"""Shared print page preference handling for Qt printers."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QPageLayout, QPageSize
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo

from silverestimate.infrastructure.settings import (
    SettingsKey,
    as_settings_store,
    get_app_settings,
)

LOGGER = logging.getLogger(__name__)

DEFAULT_PRINT_MARGINS = (10, 2, 10, 2)
DEFAULT_PAGE_SIZE = "A4"
DEFAULT_ORIENTATION = "Landscape"
DEFAULT_PREVIEW_ZOOM = 1.25
SUPPORTED_ORIENTATIONS = ("Portrait", "Landscape")

_PAGE_SIZE_IDS = {
    "A4": QPageSize.PageSizeId.A4,
    "A5": QPageSize.PageSizeId.A5,
    "Letter": QPageSize.PageSizeId.Letter,
    "Letter / ANSI A": QPageSize.PageSizeId.Letter,
    "Legal": QPageSize.PageSizeId.Legal,
}
_PAGE_SIZE_LABELS_BY_ID = {
    QPageSize.PageSizeId.A4: "A4",
    QPageSize.PageSizeId.A5: "A5",
    QPageSize.PageSizeId.Letter: "Letter",
    QPageSize.PageSizeId.Legal: "Legal",
}


@dataclass(frozen=True)
class PrintPageSettings:
    """Normalized page settings persisted under the print/ namespace."""

    margins: tuple[int, int, int, int] = DEFAULT_PRINT_MARGINS
    default_printer: str = ""
    page_size: str = DEFAULT_PAGE_SIZE
    page_size_name: str = DEFAULT_PAGE_SIZE
    page_width_mm: float = 0.0
    page_height_mm: float = 0.0
    orientation: str = DEFAULT_ORIENTATION

    def to_qpage_size(self) -> QPageSize:
        if _is_retired_page_size(self.page_size) or _is_retired_page_size(
            self.page_size_name
        ):
            return QPageSize(_PAGE_SIZE_IDS[DEFAULT_PAGE_SIZE])
        if self.page_size in _PAGE_SIZE_IDS:
            return QPageSize(_PAGE_SIZE_IDS[self.page_size])
        if self.page_width_mm > 0 and self.page_height_mm > 0:
            return QPageSize(
                QSizeF(float(self.page_width_mm), float(self.page_height_mm)),
                QPageSize.Unit.Millimeter,
                self.page_size_name or self.page_size or "Custom",
            )
        return QPageSize(_PAGE_SIZE_IDS[DEFAULT_PAGE_SIZE])


def load_print_page_settings(settings) -> PrintPageSettings:
    """Load and normalize persisted printer page preferences."""
    store = as_settings_store(settings)
    page_size, page_size_name, width_mm, height_mm = _load_page_size(store)
    return PrintPageSettings(
        margins=load_margins(store),
        default_printer=load_default_printer(store),
        page_size=page_size,
        page_size_name=page_size_name,
        page_width_mm=width_mm,
        page_height_mm=height_mm,
        orientation=load_orientation(store),
    )


def load_default_printer(settings) -> str:
    """Return the saved printer name, or nothing for the system default."""
    store = as_settings_store(settings)
    return _clean_text(store.get_text(SettingsKey.PRINT_DEFAULT_PRINTER))


def save_print_page_settings(settings, state: PrintPageSettings) -> None:
    """Persist normalized page preferences, including clearing blank printers."""
    store = as_settings_store(settings)
    store.set(SettingsKey.PRINT_MARGINS, serialize_margins(state.margins))
    if state.default_printer:
        store.set(SettingsKey.PRINT_DEFAULT_PRINTER, state.default_printer)
    else:
        store.remove(SettingsKey.PRINT_DEFAULT_PRINTER)

    page_size = _clean_text(state.page_size) or DEFAULT_PAGE_SIZE
    page_size_name = _clean_text(state.page_size_name) or page_size
    retired_page_size = _is_retired_page_size(page_size) or _is_retired_page_size(
        page_size_name
    )
    if retired_page_size:
        page_size = DEFAULT_PAGE_SIZE
        page_size_name = DEFAULT_PAGE_SIZE
    store.set(SettingsKey.PRINT_PAGE_SIZE, page_size)
    store.set(SettingsKey.PRINT_PAGE_SIZE_NAME, page_size_name)

    width_mm = float(state.page_width_mm or 0.0)
    height_mm = float(state.page_height_mm or 0.0)
    if retired_page_size or page_size in _PAGE_SIZE_IDS:
        width_mm = height_mm = 0.0

    if width_mm > 0 and height_mm > 0:
        store.set(SettingsKey.PRINT_PAGE_WIDTH_MM, width_mm)
        store.set(SettingsKey.PRINT_PAGE_HEIGHT_MM, height_mm)
    else:
        store.remove(SettingsKey.PRINT_PAGE_WIDTH_MM)
        store.remove(SettingsKey.PRINT_PAGE_HEIGHT_MM)

    orientation = (
        state.orientation
        if state.orientation in SUPPORTED_ORIENTATIONS
        else DEFAULT_ORIENTATION
    )
    store.set(SettingsKey.PRINT_ORIENTATION, orientation)


def apply_print_page_settings_to_printer(
    printer: QPrinter,
    state: PrintPageSettings,
    *,
    include_default_printer: bool = True,
) -> None:
    """Apply persisted page preferences to a QPrinter.

    Qt answers an unknown printer name by quietly using another printer. A
    saved printer that is missing is therefore left unset here, and
    ``validate_quick_print_printer`` stops the print and names it.
    """
    if include_default_printer and state.default_printer:
        if state.default_printer in available_printer_names():
            printer.setPrinterName(state.default_printer)
        else:
            LOGGER.warning("The saved printer is not available")
    printer.setPageSize(state.to_qpage_size())
    printer.setPageOrientation(qt_orientation(state.orientation))
    printer.setPageMargins(
        QMarginsF(*[float(value) for value in state.margins]),
        QPageLayout.Unit.Millimeter,
    )


def save_page_layout_changes(
    settings,
    before: QPageLayout,
    after: QPageLayout,
    *,
    include_margins: bool = True,
) -> None:
    """Persist what changed between two page layouts, and nothing else.

    A printer raises margins to its own minimum and may offer other paper, so
    its current layout is not always what the user chose.
    """
    store = as_settings_store(settings)
    if after.orientation() != before.orientation():
        store.set(SettingsKey.PRINT_ORIENTATION, orientation_name(after.orientation()))

    page_size = after.pageSize()
    if not page_size.isEquivalentTo(before.pageSize()):
        label = page_size_label(page_size)
        size_mm = page_size.size(QPageSize.Unit.Millimeter)
        store.set(SettingsKey.PRINT_PAGE_SIZE, label)
        store.set(SettingsKey.PRINT_PAGE_SIZE_NAME, page_size.name() or label)
        store.set(SettingsKey.PRINT_PAGE_WIDTH_MM, _round_mm(size_mm.width()))
        store.set(SettingsKey.PRINT_PAGE_HEIGHT_MM, _round_mm(size_mm.height()))

    margins = _whole_margins(after)
    if include_margins and margins != _whole_margins(before):
        store.set(SettingsKey.PRINT_MARGINS, serialize_margins(margins))


def copy_printer_page_layout(source: QPrinter, target: QPrinter) -> None:
    """Copy page size, orientation, and margins from one printer to another."""
    layout = source.pageLayout()
    target.setPageSize(layout.pageSize())
    target.setPageOrientation(layout.orientation())
    target.setPageMargins(
        layout.margins(QPageLayout.Unit.Millimeter),
        QPageLayout.Unit.Millimeter,
    )


def load_margins(settings) -> tuple[int, int, int, int]:
    store = as_settings_store(settings)
    raw_value = store.read(
        SettingsKey.PRINT_MARGINS,
        serialize_margins(DEFAULT_PRINT_MARGINS),
    )
    try:
        if isinstance(raw_value, (list, tuple)):
            values = tuple(int(value) for value in raw_value)
        else:
            values = tuple(int(part.strip()) for part in str(raw_value).split(","))
        if len(values) != 4:
            raise ValueError("expected four margin values")
    except TypeError, ValueError:
        LOGGER.warning("Invalid margin format in settings: %r", raw_value)
        return DEFAULT_PRINT_MARGINS
    return (
        max(0, values[0]),
        max(0, values[1]),
        max(0, values[2]),
        max(0, values[3]),
    )


def serialize_margins(margins: tuple[int, int, int, int]) -> str:
    return ",".join(str(max(0, int(value))) for value in margins)


def _whole_margins(layout: QPageLayout) -> tuple[int, int, int, int]:
    margins = layout.margins(QPageLayout.Unit.Millimeter)
    return (
        max(0, round(margins.left())),
        max(0, round(margins.top())),
        max(0, round(margins.right())),
        max(0, round(margins.bottom())),
    )


def load_orientation(settings) -> str:
    raw_value = as_settings_store(settings).read(SettingsKey.PRINT_ORIENTATION)
    if raw_value in SUPPORTED_ORIENTATIONS:
        return str(raw_value)
    if raw_value is not None:
        LOGGER.warning(
            "Invalid %s setting value %r; using %s",
            SettingsKey.PRINT_ORIENTATION,
            raw_value,
            DEFAULT_ORIENTATION,
        )
    return DEFAULT_ORIENTATION


def qt_orientation(orientation: str) -> QPageLayout.Orientation:
    return (
        QPageLayout.Orientation.Landscape
        if orientation == "Landscape"
        else QPageLayout.Orientation.Portrait
    )


def orientation_name(orientation: QPageLayout.Orientation) -> str:
    return (
        "Landscape" if orientation == QPageLayout.Orientation.Landscape else "Portrait"
    )


def page_size_label(page_size: QPageSize) -> str:
    try:
        page_id = page_size.id()
    except Exception:
        page_id = None
    if page_id in _PAGE_SIZE_LABELS_BY_ID:
        return _PAGE_SIZE_LABELS_BY_ID[page_id]
    raw_name = (page_size.name() or "").strip()
    lowered = raw_name.lower()
    if lowered.startswith("letter"):
        return "Letter"
    if _is_retired_page_size(raw_name):
        return DEFAULT_PAGE_SIZE
    return raw_name or DEFAULT_PAGE_SIZE


def available_printer_names() -> set[str]:
    try:
        return {
            name
            for printer_name in QPrinterInfo.availablePrinterNames()
            if (name := _clean_text(printer_name))
        }
    except Exception as exc:
        LOGGER.warning("Failed to read available printers: %s", exc)
        return set()


def default_printer_name() -> str:
    try:
        return _clean_text(QPrinterInfo.defaultPrinter().printerName())
    except Exception:
        return ""


def validate_quick_print_printer(printer: QPrinter) -> tuple[bool, str]:
    """Return whether quick print has a usable target printer.

    The saved printer decides, not the one Qt fell back to without it.
    """
    names = available_printer_names()
    current_name = _clean_text(printer.printerName())
    saved_name = load_default_printer(get_app_settings())
    printer_name = saved_name or current_name
    if not names:
        return (
            False,
            "No printers are available. Add or reconnect a printer, then try again.",
        )
    if printer_name and printer_name not in names:
        return (
            False,
            f"The selected printer '{printer_name}' is no longer available. "
            "Choose another printer before quick printing.",
        )
    if saved_name and current_name != saved_name:
        # It came back after this preview opened on another printer.
        return (
            False,
            f"This preview was opened while '{saved_name}' was not available. "
            "Close it and open it again to print there.",
        )
    if not printer_name:
        system_default = default_printer_name()
        if not system_default or system_default not in names:
            return (
                False,
                "No default printer is configured. Choose a printer before quick printing.",
            )
    return True, ""


def _load_page_size(settings) -> tuple[str, str, float, float]:
    store = as_settings_store(settings)
    raw_page_size = _clean_text(
        store.get_text(SettingsKey.PRINT_PAGE_SIZE, DEFAULT_PAGE_SIZE)
    )
    raw_page_size = "Letter" if raw_page_size == "Letter / ANSI A" else raw_page_size
    custom_name = _clean_text(
        store.get_text(SettingsKey.PRINT_PAGE_SIZE_NAME, raw_page_size)
    )
    if _is_retired_page_size(raw_page_size) or _is_retired_page_size(custom_name):
        LOGGER.info("Retired print page size found; using %s", DEFAULT_PAGE_SIZE)
        return DEFAULT_PAGE_SIZE, DEFAULT_PAGE_SIZE, 0.0, 0.0
    width_mm = store.get_float(
        SettingsKey.PRINT_PAGE_WIDTH_MM,
        0.0,
        minimum=0.0,
    )
    height_mm = store.get_float(
        SettingsKey.PRINT_PAGE_HEIGHT_MM,
        0.0,
        minimum=0.0,
    )

    if raw_page_size in _PAGE_SIZE_IDS:
        return raw_page_size, raw_page_size, 0.0, 0.0
    if width_mm > 0 and height_mm > 0:
        label = custom_name or raw_page_size or "Custom"
        return label, label, width_mm, height_mm

    LOGGER.warning(
        "Invalid %s setting value %r; using %s",
        SettingsKey.PRINT_PAGE_SIZE,
        raw_page_size,
        DEFAULT_PAGE_SIZE,
    )
    return DEFAULT_PAGE_SIZE, DEFAULT_PAGE_SIZE, 0.0, 0.0


def _clean_text(value) -> str:
    return str(value or "").strip()


def _is_retired_page_size(value: object) -> bool:
    return "thermal" in _clean_text(value).casefold()


def _round_mm(value: float) -> float:
    return float(round(float(value), 3))
