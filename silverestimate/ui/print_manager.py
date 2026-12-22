"""Prepare reports and send them to the preview, a PDF file or a printer."""

from __future__ import annotations

import logging
import os
import re
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from PySide6.QtGui import QFont
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtWidgets import QWidget

from silverestimate.infrastructure.settings import SettingsKey, get_app_settings
from silverestimate.services.settings_service import FontSettings, SettingsService

from .print_page_settings import (
    copy_printer_page_layout,
    load_print_page_settings,
    quick_print_problem,
    set_up_printer,
)
from .print_painter import PrintLayoutError, paint_report
from .print_preview import PrintPreviewDialog
from .print_report import Report, bar_list_report, estimate_report

LOGGER = logging.getLogger(__name__)


class PrintOutputStatus(str, Enum):
    SUCCESS = "success"
    CANCELLED = "cancelled"
    VALIDATION_FAILED = "validation_failed"
    FAILED = "failed"


@dataclass(frozen=True)
class PrintOutputOutcome:
    """What became of a print or a PDF export."""

    status: PrintOutputStatus
    message: str = ""
    output_path: str = ""

    @property
    def succeeded(self) -> bool:
        return self.status is PrintOutputStatus.SUCCESS

    @property
    def cancelled(self) -> bool:
        return self.status is PrintOutputStatus.CANCELLED


@dataclass(frozen=True)
class PrintPayload:
    """A finished report with its window title and PDF file name."""

    report: Report
    title: str
    file_name: str
    # Prepares it again with the Tunch column shown or hidden.
    with_tunch: Callable[[bool], PrintPayload] | None = None


class PrintManager:
    """The printer, print font and Tunch choice, as saved, for one print."""

    def __init__(self) -> None:
        settings = get_app_settings()
        self.print_font = SettingsService().load_print_font(QFont("Arial", 8))
        self.show_tunch = settings.get_bool(SettingsKey.PRINT_SHOW_TUNCH, False)
        self.printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        set_up_printer(self.printer, load_print_page_settings(settings))

    def set_print_font(self, font: QFont) -> None:
        """Use a print font from now on, for estimates and bar lists alike."""
        self.print_font = FontSettings.from_qfont(font).to_qfont()
        SettingsService().save_print_font(self.print_font)

    def estimate_payload(self, data: Mapping[str, Any]) -> PrintPayload:
        """Prepare an estimate; ``data`` is shaped like a loaded estimate."""
        voucher_no = data["header"]["voucher_no"]
        state = data.get("_preview_state")
        title = f"Print Preview - Estimate {voucher_no}"

        def prepare(show_tunch: bool) -> PrintPayload:
            return PrintPayload(
                report=estimate_report(data, show_tunch=show_tunch),
                title=f"{title} — {state}" if state else title,
                file_name=_file_name(f"Estimate-{voucher_no}"),
                with_tunch=prepare,
            )

        return prepare(self.show_tunch)

    def bar_list_payload(
        self, details: Mapping[str, Any], bars: Iterable[Mapping[str, Any]]
    ) -> PrintPayload:
        identifier = details["list_identifier"]
        return PrintPayload(
            report=bar_list_report(details, bars),
            title=f"Print Preview - List {identifier}",
            file_name=_file_name(f"Silver-Bar-List-{identifier}"),
        )

    def paint(self, printer: QPrinter, payload: PrintPayload) -> None:
        paint_report(printer, payload.report, self.print_font)

    def show_preview(
        self, payload: PrintPayload, parent: QWidget | None = None
    ) -> PrintOutputOutcome:
        """Show the preview until it closes; the outcome is about printing only."""
        preview = PrintPreviewDialog(self, payload, parent)
        return preview.run() or PrintOutputOutcome(PrintOutputStatus.CANCELLED)

    def quick_print(self, payload: PrintPayload) -> PrintOutputOutcome:
        """Print on the saved printer without asking anything."""
        problem = quick_print_problem(self.printer)
        if problem:
            return PrintOutputOutcome(PrintOutputStatus.VALIDATION_FAILED, problem)
        try:
            self.paint(self.printer, payload)
        except PrintLayoutError as exc:
            return PrintOutputOutcome(PrintOutputStatus.FAILED, str(exc))
        except Exception as exc:
            LOGGER.warning("Printing failed: %s", exc, exc_info=True)
            return PrintOutputOutcome(
                PrintOutputStatus.FAILED,
                "Could not send the document to the printer.\n\n"
                "Check that the selected printer is available, then try again.",
            )
        if self.printer.printerState() == QPrinter.PrinterState.Aborted:
            return PrintOutputOutcome(PrintOutputStatus.CANCELLED)
        if self.printer.printerState() == QPrinter.PrinterState.Error:
            return PrintOutputOutcome(
                PrintOutputStatus.FAILED,
                "The printer reported an error. Check the printer and try again.",
            )
        LOGGER.info("Printed %s on %s", payload.title, self.printer.printerName())
        return PrintOutputOutcome(PrintOutputStatus.SUCCESS)

    def export_pdf(self, payload: PrintPayload, path: str) -> PrintOutputOutcome:
        """Write a PDF; a file already there is replaced only by a finished one."""
        if not path.lower().endswith(".pdf"):
            path = f"{path}.pdf"
        path = os.path.abspath(path)
        try:
            self._write_pdf(payload, path)
        except PrintLayoutError as exc:
            message = str(exc)
        except Exception as exc:
            LOGGER.warning("Could not save PDF %s: %s", path, exc, exc_info=True)
            if isinstance(exc, PermissionError):
                hint = (
                    "The file may be open in another program, or you may not have "
                    "permission to save in that folder."
                )
            elif isinstance(exc, FileNotFoundError):
                hint = "The target folder may no longer exist."
            else:
                hint = "Choose a different location and try again."
            message = f"Could not save the PDF to:\n{path}\n\n{hint}"
        else:
            LOGGER.info("PDF saved: %s", path)
            return PrintOutputOutcome(
                PrintOutputStatus.SUCCESS, f"PDF saved to:\n{path}", path
            )
        return PrintOutputOutcome(PrintOutputStatus.FAILED, message, path)

    def _write_pdf(self, payload: PrintPayload, path: str) -> None:
        handle, unfinished = tempfile.mkstemp(
            prefix=".silverestimate-", suffix=".pdf", dir=os.path.dirname(path)
        )
        os.close(handle)
        try:
            pdf = QPrinter(QPrinter.PrinterMode.HighResolution)
            pdf.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
            pdf.setOutputFileName(unfinished)
            copy_printer_page_layout(self.printer, pdf)
            self.paint(pdf, payload)
            if not os.path.getsize(unfinished):
                raise RuntimeError("The PDF came out empty.")
            os.replace(unfinished, path)
        except BaseException:
            try:
                os.remove(unfinished)
            except OSError:
                LOGGER.debug("Could not remove the unfinished PDF %s", unfinished)
            raise


def _file_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") + ".pdf"
