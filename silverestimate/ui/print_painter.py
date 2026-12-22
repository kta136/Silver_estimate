"""Draw reports: the same painter serves the preview, PDF files and paper."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPageLayout,
    QPaintDevice,
    QPainter,
    QPen,
)
from PySide6.QtPrintSupport import QPrinter

from .print_report import Alignment, Column, Report, Section

TEXT = QColor("#111827")
MUTED_TEXT = QColor("#4b5563")
BORDER = QColor("#6b7280")
GRID = QColor("#cbd5e1")
ALTERNATE_ROW = QColor("#f8fafc")
SUMMARY_TITLE = QColor("#1f2937")
WHITE = QColor("#ffffff")

_QT_ALIGNMENT = {
    "left": Qt.AlignmentFlag.AlignLeft,
    "center": Qt.AlignmentFlag.AlignHCenter,
    "right": Qt.AlignmentFlag.AlignRight,
}


@dataclass(frozen=True)
class _Look:
    """What differs between the two reports besides their text."""

    title: Alignment
    section: Alignment
    # A section title gets a box in this colour, or none.
    section_box: QColor | None
    headings: QColor
    total: QColor
    into_bottom_margin: bool


_LOOKS = {
    "estimate": _Look(
        title="left",
        section="left",
        section_box=None,
        headings=QColor("#f4f5f6"),
        total=QColor("#e0f2f3"),
        into_bottom_margin=False,
    ),
    "bar_list": _Look(
        title="center",
        section="center",
        section_box=QColor("#dbeafe"),
        headings=QColor("#e5e7eb"),
        total=QColor("#f3f4f6"),
        into_bottom_margin=True,
    ),
}


class PrintLayoutError(ValueError):
    """The report cannot fit the page with this font, paper and margins."""

    def __init__(self) -> None:
        super().__init__(
            "The printable page is too small for this report.\n\n"
            "Choose a smaller print font, smaller margins or larger paper."
        )


def paint_report(printer: QPrinter, report: Report, font: QFont) -> None:
    """Paint a report onto a preview, PDF file or printer, page by page."""
    restore_margin = None
    if _LOOKS[report.kind].into_bottom_margin:
        restore_margin = open_bottom_margin(printer)
    try:
        area = printer.pageRect(QPrinter.Unit.DevicePixel)
        style = _Style(font, printer, printer.resolution())
        # Before the painter starts the job: a report that does not fit must
        # not leave a blank page behind.
        pages = _paginate(report, style, area.height())
        painter = QPainter()
        if not painter.begin(printer):
            raise RuntimeError("Could not start painting the report.")
        try:
            drawing = _Drawing(painter, report, style, area.width())
            for index, page in enumerate(pages):
                if index and not printer.newPage():
                    raise RuntimeError("Could not start another page.")
                drawing.draw_page(page)
        finally:
            painter.end()
    finally:
        if restore_margin is not None:
            restore_margin()


def paint_first_page_image(
    report: Report, page_layout: QPageLayout, font: QFont, *, longest_side: int = 1200
) -> QImage:
    """Paint the first page onto an image, for the sample in Settings."""
    points = page_layout.fullRectPoints()
    resolution = max(
        72, round(longest_side * 72 / max(points.width(), points.height()))
    )
    area = page_layout.paintRectPixels(resolution)
    image = QImage(
        page_layout.fullRectPixels(resolution).size(),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.setDotsPerMeterX(round(resolution / 0.0254))
    image.setDotsPerMeterY(round(resolution / 0.0254))
    image.fill(Qt.GlobalColor.white)
    style = _Style(font, image, resolution)
    pages = _paginate(report, style, area.height())
    painter = QPainter(image)
    try:
        painter.translate(area.topLeft())
        _Drawing(painter, report, style, area.width()).draw_page(pages[0])
    finally:
        painter.end()
    return image


def paint_notice(printer: QPrinter, text: str) -> None:
    """Write a message on the page where a preview has no report to show."""
    painter = QPainter()
    if not painter.begin(printer):
        return
    try:
        painter.setFont(QFont("Arial", 12))
        area = printer.pageRect(QPrinter.Unit.DevicePixel)
        painter.drawText(
            QRectF(0.0, 0.0, area.width(), area.height()),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
            text,
        )
    finally:
        painter.end()


def open_bottom_margin(printer: QPrinter) -> Callable[[], None]:
    """Use the printer's smallest bottom margin; call the result to undo that.

    The caller keeps using the printer: a changed margin would show up in Page
    Setup and in the next report.
    """
    page_layout = printer.pageLayout()
    unit = page_layout.units()
    own_margins = page_layout.margins(unit)
    margins = page_layout.margins(unit)
    margins.setBottom(page_layout.minimumMargins().bottom())
    printer.setPageMargins(margins, unit)

    def restore() -> None:
        printer.setPageMargins(own_margins, unit)

    return restore


@dataclass(frozen=True)
class _Face:
    """A font with its measurements on the device being painted."""

    font: QFont
    metrics: QFontMetricsF

    @classmethod
    def of(cls, font: QFont, size: float, device: QPaintDevice) -> _Face:
        font = QFont(font)
        font.setPointSizeF(max(1.0, size))
        return cls(font, QFontMetricsF(font, device))

    @property
    def height(self) -> float:
        return self.metrics.height()

    def width_of(self, text: str) -> float:
        return self.metrics.horizontalAdvance(text)


class _Style:
    """Fonts, heights and lines, all following from the print font."""

    def __init__(self, font: QFont, device: QPaintDevice, resolution: int) -> None:
        size = font.pointSizeF()
        bold = QFont(font)
        bold.setBold(True)
        self.base = _Face.of(font, size, device)
        self.bold = _Face.of(bold, size, device)
        self.title = _Face.of(bold, size + 2.0, device)
        self.section = _Face.of(bold, size + 0.5, device)
        self.figure = _Face.of(bold, size + 1.0, device)

        self.padding = max(2.0, self.base.width_of(" ") * 0.65)
        self.title_height = self.title.height * 1.35
        self.info_height = self.bold.height * 1.45
        self.note_height = self.base.height * 1.35
        self.header_gap = self.base.height * 0.45
        self.section_height = self.section.height * 1.45
        self.headings_height = self.bold.height * 1.75
        self.row_height = self.base.height * 1.55
        self.total_height = self.bold.height * 1.65
        self.section_gap = self.row_height * 0.5
        self.figure_height = self.figure.height * 2.65
        self.summary_gap = self.base.height * 0.65

        self.thin = QPen(GRID, max(1.0, resolution / 300.0))
        self.border = QPen(BORDER, max(1.0, resolution / 180.0))
        self.strong = QPen(TEXT, max(1.0, resolution / 90.0))

    @property
    def table_top(self) -> float:
        return self.section_height + self.headings_height

    def summary_height(self, report: Report) -> float:
        if not report.summary:
            return 0.0
        height = self.summary_gap + self.info_height + self.figure_height
        if report.last_balance:
            height += self.info_height + self.summary_gap
        return height


@dataclass
class _Part:
    """The rows of a section that stand on one page."""

    section: Section
    rows: tuple[tuple[str, ...], ...]
    continued: bool
    total: bool


@dataclass
class _Page:
    parts: list[_Part] = field(default_factory=list)
    used: float = 0.0
    summary: bool = False


def _paginate(report: Report, style: _Style, page_height: float) -> list[_Page]:
    header = style.title_height + style.info_height + style.header_gap
    if report.note:
        header += style.note_height
    room = page_height - header
    pages = [_Page()]
    for section in report.sections:
        _place_section(pages, section, style, room)
    if report.summary:
        _place_summary(pages, style, room, style.summary_height(report))
    return pages


def _place_section(
    pages: list[_Page], section: Section, style: _Style, room: float
) -> None:
    rows = section.rows
    continued = False
    while rows:
        page = pages[-1]
        free = room - page.used - style.table_top
        # The last row stays together with its total.
        least = style.row_height + (style.total_height if len(rows) == 1 else 0.0)
        if page.used and free < least:
            page = _Page()
            pages.append(page)
            free = room - style.table_top
        if len(rows) * style.row_height + style.total_height <= free:
            take = len(rows)
        else:
            take = min(int(free // style.row_height), len(rows) - 1)
        if take <= 0:
            raise PrintLayoutError
        page.parts.append(
            _Part(section, rows[:take], continued, total=take == len(rows))
        )
        page.used += style.table_top + take * style.row_height
        rows = rows[take:]
        continued = True
        if rows:
            pages.append(_Page())
        else:
            page.used += style.total_height + style.section_gap


def _place_summary(
    pages: list[_Page], style: _Style, room: float, height: float
) -> None:
    if height > room:
        raise PrintLayoutError
    page = pages[-1]
    if page.used and page.used + height > room:
        # The summary goes to a new page and takes the last few rows along, so
        # that it does not stand there alone.
        part = page.parts[-1]
        fixed = style.table_top + style.total_height + style.section_gap
        fitting = int((room - height - fixed) // style.row_height)
        spare = len(part.rows) - (1 if len(page.parts) == 1 else 0)
        count = min(fitting, spare, max(1, min(8, len(part.rows) // 3)))
        summary_page = _Page()
        pages.append(summary_page)
        if count > 0:
            kept, moved = part.rows[:-count], part.rows[-count:]
            # A section moved whole starts there; it does not continue.
            summary_page.parts.append(
                _Part(part.section, moved, bool(kept) or part.continued, total=True)
            )
            if kept:
                part.rows = kept
                part.total = False
            else:
                page.parts.pop()
        page = summary_page
    page.summary = True


class _Drawing:
    """Draws the pages of one report from the top down."""

    def __init__(
        self, painter: QPainter, report: Report, style: _Style, width: float
    ) -> None:
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self._painter = painter
        self._report = report
        self._look = _LOOKS[report.kind]
        self._style = style
        self._width = width
        self._y = 0.0

    def draw_page(self, page: _Page) -> None:
        self._y = 0.0
        self._draw_header()
        for part in page.parts:
            self._draw_part(part)
        if page.summary:
            self._draw_summary()

    def _draw_header(self) -> None:
        style, report = self._style, self._report
        self._text(
            self._next_band(style.title_height),
            report.title,
            style.title,
            self._look.title,
        )
        band = self._next_band(style.info_height)
        half = self._width / 2.0
        self._text(band.adjusted(0.0, 0.0, -half, 0.0), report.left, style.bold)
        self._text(
            band.adjusted(half, 0.0, 0.0, 0.0), report.right, style.bold, "right"
        )
        if report.note:
            self._text(
                self._next_band(style.note_height),
                f"Note: {report.note}",
                style.base,
                color=MUTED_TEXT,
            )
        self._painter.setPen(style.strong)
        self._painter.drawLine(0, int(self._y), int(self._width), int(self._y))
        self._y += style.header_gap

    def _draw_part(self, part: _Part) -> None:
        style, look, section = self._style, self._look, part.section
        band = self._next_band(style.section_height)
        if look.section_box is not None:
            self._box(band, look.section_box, style.border)
        title = f"{section.title} (continued)" if part.continued else section.title
        self._text(band, title, style.section, look.section)

        titles = tuple(column.title for column in section.columns)
        self._draw_strong_row(
            section.columns, titles, style.headings_height, look.headings
        )
        for index, row in enumerate(part.rows):
            band = self._next_band(style.row_height)
            self._box(band, ALTERNATE_ROW if index % 2 else WHITE, style.thin)
            if len(row) == 1:
                self._text(band, row[0], style.base, "center")
            else:
                self._draw_cells(band, section.columns, row, style.base)
        if part.total:
            self._draw_strong_row(
                section.columns,
                section.total,
                style.total_height,
                look.total,
                gap=style.section_gap,
            )

    def _draw_strong_row(
        self,
        columns: tuple[Column, ...],
        values: tuple[str, ...],
        height: float,
        background: QColor,
        *,
        gap: float = 0.0,
    ) -> None:
        band = self._next_band(height, gap)
        self._box(band, background, self._style.border)
        self._draw_cells(band, columns, values, self._style.bold, never_cut=True)

    def _draw_cells(
        self,
        band: QRectF,
        columns: tuple[Column, ...],
        values: tuple[str, ...],
        face: _Face,
        *,
        never_cut: bool = False,
    ) -> None:
        whole = sum(column.width for column in columns)
        edges = [0.0]
        for column in columns:
            edges.append(edges[-1] + column.width)
        lefts = [self._width * edge / whole for edge in edges]
        for index, (column, value) in enumerate(zip(columns, values, strict=True)):
            cell = QRectF(
                lefts[index], band.y(), lefts[index + 1] - lefts[index], band.height()
            )
            shrink = never_cut or not column.cut
            self._text(cell, value, face, column.alignment, shrink=shrink)
        self._painter.setPen(self._style.thin)
        for x in lefts[1:-1]:
            self._painter.drawLine(int(x), int(band.top()), int(x), int(band.bottom()))

    def _draw_summary(self) -> None:
        style, metrics = self._style, self._report.summary
        if self._report.last_balance:
            self._text(
                self._next_band(style.info_height, style.summary_gap),
                self._report.last_balance,
                style.base,
                color=MUTED_TEXT,
                shrink=True,
            )
        self._y += style.summary_gap
        band = self._next_band(style.info_height)
        self._box(band, SUMMARY_TITLE, style.border)
        self._text(band, "FINAL SILVER & AMOUNT", style.bold, "center", WHITE)

        band = self._next_band(style.figure_height)
        width = self._width / len(metrics)
        for index, metric in enumerate(metrics):
            box = QRectF(width * index, band.y(), width, band.height())
            self._box(
                box,
                self._look.total if metric.emphasis else WHITE,
                style.strong if metric.emphasis else style.border,
            )
            label = QRectF(box)
            label.setHeight(box.height() * 0.42)
            self._text(
                label, metric.label, style.base, "center", MUTED_TEXT, shrink=True
            )
            figure = box.adjusted(0.0, box.height() * 0.38, 0.0, 0.0)
            self._text(figure, metric.value, style.figure, "center", shrink=True)

    def _next_band(self, height: float, gap: float = 0.0) -> QRectF:
        """Return the next strip across the page and move below it and its gap."""
        band = QRectF(0.0, self._y, self._width, height)
        self._y += height + gap
        return band

    def _box(self, rect: QRectF, background: QColor, line: QPen) -> None:
        self._painter.fillRect(rect, background)
        self._painter.setPen(line)
        self._painter.drawRect(rect)

    def _text(
        self,
        rect: QRectF,
        text: str,
        face: _Face,
        alignment: Alignment = "left",
        color: QColor = TEXT,
        *,
        shrink: bool = False,
    ) -> None:
        """Draw one line; long text is cut with "…", or gets a smaller font."""
        inner = rect.adjusted(self._style.padding, 0.0, -self._style.padding, 0.0)
        width = max(0, int(inner.width()))
        if shrink:
            face = self._shrunk(face, text, width)
        self._painter.setFont(face.font)
        self._painter.setPen(color)
        self._painter.drawText(
            inner,
            _QT_ALIGNMENT[alignment]
            | Qt.AlignmentFlag.AlignVCenter
            | Qt.TextFlag.TextSingleLine,
            face.metrics.elidedText(text, Qt.TextElideMode.ElideRight, width),
        )

    def _shrunk(self, face: _Face, text: str, width: int) -> _Face:
        needed = face.width_of(text)
        if needed <= width:
            return face
        target = max(1.0, width - 2.0)
        size = face.font.pointSizeF()
        while needed > target and size > 1.0:
            size = max(1.0, size * target / needed * 0.95)
            face = _Face.of(face.font, size, self._painter.device())
            needed = face.width_of(text)
        return face
