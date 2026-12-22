"""The saved printer, paper, margins and preview zoom."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QPageLayout, QPageSize
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo

from silverestimate.infrastructure.settings import (
    ApplicationSettings,
    SettingsKey,
    get_app_settings,
)

LOGGER = logging.getLogger(__name__)

DEFAULT_PRINT_MARGINS = (10, 2, 10, 2)
DEFAULT_PAGE_SIZE = "A4"
DEFAULT_ORIENTATION = "Landscape"
DEFAULT_PREVIEW_ZOOM = 1.25
ORIENTATIONS = {
    "Portrait": QPageLayout.Orientation.Portrait,
    "Landscape": QPageLayout.Orientation.Landscape,
}
# Every other paper is kept by its name and dimensions.
PAGE_SIZES = {
    "A4": QPageSize.PageSizeId.A4,
    "A5": QPageSize.PageSizeId.A5,
    "Letter": QPageSize.PageSizeId.Letter,
    "Legal": QPageSize.PageSizeId.Legal,
}


@dataclass(frozen=True)
class PrintPageSettings:
    """Margins are left, top, right and bottom in whole millimetres."""

    margins: tuple[int, int, int, int] = DEFAULT_PRINT_MARGINS
    default_printer: str = ""
    page_size: str = DEFAULT_PAGE_SIZE
    page_width_mm: float = 0.0
    page_height_mm: float = 0.0
    orientation: str = DEFAULT_ORIENTATION
    preview_zoom: float = DEFAULT_PREVIEW_ZOOM

    @property
    def paper(self) -> tuple[str, float, float]:
        return self.page_size, self.page_width_mm, self.page_height_mm

    def qt_page_size(self) -> QPageSize:
        if self.page_size in PAGE_SIZES:
            return QPageSize(PAGE_SIZES[self.page_size])
        return QPageSize(
            QSizeF(self.page_width_mm, self.page_height_mm),
            QPageSize.Unit.Millimeter,
            self.page_size,
        )

    def qt_page_layout(self) -> QPageLayout:
        return QPageLayout(
            self.qt_page_size(),
            ORIENTATIONS[self.orientation],
            QMarginsF(*self.margins),
            QPageLayout.Unit.Millimeter,
        )


def load_print_page_settings(settings: ApplicationSettings) -> PrintPageSettings:
    """Read the saved choices; anything unusable falls back to its default."""
    page_size, width_mm, height_mm = _load_paper(settings)
    orientation = settings.get_text(SettingsKey.PRINT_ORIENTATION, DEFAULT_ORIENTATION)
    if orientation not in ORIENTATIONS:
        LOGGER.warning("Unusable saved print orientation: %r", orientation)
        orientation = DEFAULT_ORIENTATION
    return PrintPageSettings(
        margins=_load_margins(settings),
        default_printer=load_default_printer(settings),
        page_size=page_size,
        page_width_mm=width_mm,
        page_height_mm=height_mm,
        orientation=orientation,
        preview_zoom=load_preview_zoom(settings),
    )


def load_default_printer(settings: ApplicationSettings) -> str:
    """Return the saved printer name, or nothing for the system default."""
    return settings.get_text(SettingsKey.PRINT_DEFAULT_PRINTER).strip()


def load_preview_zoom(settings: ApplicationSettings) -> float:
    return settings.get_float(
        SettingsKey.PRINT_PREVIEW_ZOOM, DEFAULT_PREVIEW_ZOOM, minimum=0.1, maximum=5.0
    )


def _load_margins(settings: ApplicationSettings) -> tuple[int, int, int, int]:
    raw = settings.read(SettingsKey.PRINT_MARGINS)
    if raw is None:
        return DEFAULT_PRINT_MARGINS
    try:
        # QSettings hands a comma-separated value back as a list.
        parts = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
        left, top, right, bottom = (max(0, int(part)) for part in parts)
    except TypeError, ValueError:
        LOGGER.warning("Unusable saved print margins: %r", raw)
        return DEFAULT_PRINT_MARGINS
    return left, top, right, bottom


def _load_paper(settings: ApplicationSettings) -> tuple[str, float, float]:
    page_size = settings.get_text(
        SettingsKey.PRINT_PAGE_SIZE, DEFAULT_PAGE_SIZE
    ).strip()
    name = settings.get_text(SettingsKey.PRINT_PAGE_SIZE_NAME, page_size).strip()
    width = settings.get_float(SettingsKey.PRINT_PAGE_WIDTH_MM, minimum=0.0)
    height = settings.get_float(SettingsKey.PRINT_PAGE_HEIGHT_MM, minimum=0.0)
    if page_size == "Letter / ANSI A":
        page_size = "Letter"
    # Receipt-roll paper was dropped; reports are not made for it.
    if "thermal" in f"{page_size} {name}".casefold():
        LOGGER.info("Retired print page size found; using %s", DEFAULT_PAGE_SIZE)
        return DEFAULT_PAGE_SIZE, 0.0, 0.0
    if page_size in PAGE_SIZES:
        return page_size, 0.0, 0.0
    if width > 0 and height > 0:
        return name or page_size or "Custom", width, height
    LOGGER.warning("Unusable saved print page size: %r", page_size)
    return DEFAULT_PAGE_SIZE, 0.0, 0.0


def save_print_page_changes(
    settings: ApplicationSettings, before: PrintPageSettings, after: PrintPageSettings
) -> None:
    """Save what differs between the two, and nothing else."""
    if after.margins != before.margins:
        settings.set(SettingsKey.PRINT_MARGINS, ",".join(map(str, after.margins)))
    if after.default_printer != before.default_printer:
        if after.default_printer:
            settings.set(SettingsKey.PRINT_DEFAULT_PRINTER, after.default_printer)
        else:
            settings.remove(SettingsKey.PRINT_DEFAULT_PRINTER)
    if after.paper != before.paper:
        settings.set(SettingsKey.PRINT_PAGE_SIZE, after.page_size)
        settings.set(SettingsKey.PRINT_PAGE_SIZE_NAME, after.page_size)
        if after.page_size in PAGE_SIZES:
            settings.remove(SettingsKey.PRINT_PAGE_WIDTH_MM)
            settings.remove(SettingsKey.PRINT_PAGE_HEIGHT_MM)
        else:
            settings.set(SettingsKey.PRINT_PAGE_WIDTH_MM, after.page_width_mm)
            settings.set(SettingsKey.PRINT_PAGE_HEIGHT_MM, after.page_height_mm)
    if after.orientation != before.orientation:
        settings.set(SettingsKey.PRINT_ORIENTATION, after.orientation)
    if after.preview_zoom != before.preview_zoom:
        settings.set(SettingsKey.PRINT_PREVIEW_ZOOM, after.preview_zoom)


def printer_page_settings(printer: QPrinter) -> PrintPageSettings:
    """Describe the page the printer is set to; its name and zoom are left out."""
    layout = printer.pageLayout()
    margins = layout.margins(QPageLayout.Unit.Millimeter)
    paper = layout.pageSize()
    label = next(
        (name for name, page_id in PAGE_SIZES.items() if page_id == paper.id()), ""
    )
    size = paper.size(QPageSize.Unit.Millimeter)
    return PrintPageSettings(
        margins=(
            max(0, round(margins.left())),
            max(0, round(margins.top())),
            max(0, round(margins.right())),
            max(0, round(margins.bottom())),
        ),
        page_size=label or paper.name() or "Custom",
        page_width_mm=0.0 if label else round(size.width(), 3),
        page_height_mm=0.0 if label else round(size.height(), 3),
        orientation=next(
            name for name, side in ORIENTATIONS.items() if side == layout.orientation()
        ),
    )


def set_up_printer(printer: QPrinter, page: PrintPageSettings) -> None:
    """Give a printer the saved printer name and page.

    Qt answers an unknown printer name by quietly using another printer. A
    saved printer that is missing is therefore left unset here, and
    ``quick_print_problem`` stops the print and names it.
    """
    if page.default_printer:
        if page.default_printer in available_printer_names():
            printer.setPrinterName(page.default_printer)
        else:
            LOGGER.warning("The saved printer is not available")
    printer.setPageSize(page.qt_page_size())
    printer.setPageOrientation(ORIENTATIONS[page.orientation])
    printer.setPageMargins(QMarginsF(*page.margins), QPageLayout.Unit.Millimeter)


def copy_printer_page_layout(source: QPrinter, target: QPrinter) -> None:
    """Copy page size, orientation, and margins from one printer to another."""
    layout = source.pageLayout()
    target.setPageSize(layout.pageSize())
    target.setPageOrientation(layout.orientation())
    target.setPageMargins(
        layout.margins(QPageLayout.Unit.Millimeter),
        QPageLayout.Unit.Millimeter,
    )


def available_printer_names() -> set[str]:
    return {name.strip() for name in QPrinterInfo.availablePrinterNames()} - {""}


def quick_print_problem(printer: QPrinter) -> str:
    """Say why printing without asking cannot work; empty when it can.

    The saved printer decides, not the one Qt fell back to without it.
    """
    names = available_printer_names()
    if not names:
        return "No printers are available. Add or reconnect a printer, then try again."
    current = printer.printerName().strip()
    saved = load_default_printer(get_app_settings())
    wanted = saved or current
    if wanted and wanted not in names:
        return (
            f"The selected printer '{wanted}' is no longer available. "
            "Choose another printer before quick printing."
        )
    if saved and current != saved:
        # It came back after this preview opened on another printer.
        return (
            f"This preview was opened while '{saved}' was not available. "
            "Close it and open it again to print there."
        )
    if not wanted and QPrinterInfo.defaultPrinter().printerName().strip() not in names:
        return (
            "No default printer is configured. Choose a printer before quick printing."
        )
    return ""
