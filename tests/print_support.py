"""Shared helpers for the printing tests. They write PDF files, never on paper."""

import os
from pathlib import Path

from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QFont, QFontDatabase, QPageLayout, QPageSize
from PySide6.QtPrintSupport import QPrinter

from silverestimate.ui.print_painter import paint_report
from tests.pdf_reader import read_pdf

MILLIMETER = QPageLayout.Unit.Millimeter


def ensure_print_fonts() -> None:
    """Load the fonts the offscreen test platform does not find by itself."""
    font_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    families = set(QFontDatabase.families())
    for family, filenames in (
        ("Arial", ("arial.ttf", "arialbd.ttf")),
        ("Courier New", ("cour.ttf", "courbd.ttf")),
    ):
        for filename in filenames:
            path = font_dir / filename
            if family not in families and path.exists():
                QFontDatabase.addApplicationFont(str(path))


def page_layout(paper="A4", orientation="Landscape", margins=(10, 10, 10, 10)):
    """Describe a page; ``paper`` is a usual size or (width, height) in mm."""
    if isinstance(paper, str):
        size = QPageSize(QPageSize.PageSizeId[paper])
    else:
        size = QPageSize(QSizeF(*paper), QPageSize.Unit.Millimeter, "Counter Slip")
    return QPageLayout(
        size,
        QPageLayout.Orientation[orientation],
        QMarginsF(*margins),
        MILLIMETER,
    )


def pdf_printer(path, layout=None) -> QPrinter:
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(path))
    printer.setPageLayout(layout or page_layout())
    return printer


def print_report(path, report, layout=None, *, font=("Arial", 8)):
    """Print a report to a PDF file and read its pages back."""
    ensure_print_fonts()
    paint_report(pdf_printer(path, layout), report, QFont(*font))
    return read_pdf(path)


def report_text(report) -> str:
    """Write a report as plain lines, with " | " between the cells of a row."""
    lines = [report.title, " | ".join(filter(None, (report.left, report.right)))]
    if report.note:
        lines.append(f"Note: {report.note}")
    for section in report.sections:
        lines.append(f"[{section.title}]")
        titles = (column.title.strip() for column in section.columns)
        lines += map(" | ".join, (titles, *section.rows, section.total))
    if report.last_balance:
        lines.append(report.last_balance)
    if report.summary:
        lines.append("[SUMMARY]")
        lines.append(" | ".join(f"{m.label}: {m.value}" for m in report.summary))
    return "\n".join(lines)


def summary_of(report) -> dict[str, str]:
    return {metric.label: metric.value for metric in report.summary}


def column_of(section, title) -> list[str]:
    """Return one column of a section: its rows, then its total."""
    titles = [column.title.strip() for column in section.columns]
    index = titles.index(title)
    return [row[index] for row in (*section.rows, section.total)]
