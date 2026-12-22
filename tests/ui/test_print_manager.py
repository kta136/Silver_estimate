"""Preparing, printing and exporting reports. Every printer here writes a PDF."""

from pathlib import Path

import pytest
from PySide6.QtGui import QFont, QPageLayout, QPageSize
from PySide6.QtPrintSupport import QPrinter

from silverestimate.infrastructure.settings import get_app_settings
from silverestimate.ui import print_manager
from silverestimate.ui.print_manager import PrintManager, PrintOutputStatus
from tests.factories import multi_section_print_estimate
from tests.pdf_reader import read_pdf
from tests.print_support import ensure_print_fonts, pdf_printer, report_text

BAR = {"weight": 10, "purity": 125.5, "fine_weight": 12.55}


@pytest.fixture
def manager(qt_app, settings_stub, tmp_path, monkeypatch):
    ensure_print_fonts()
    manager = PrintManager()
    manager.printer = pdf_printer(tmp_path / "printed.pdf")
    monkeypatch.setattr(print_manager, "quick_print_problem", lambda _printer: "")
    return manager


def _estimate_payload(manager):
    return manager.estimate_payload(multi_section_print_estimate())


def _bar_list_payload(manager):
    return manager.bar_list_payload({"list_identifier": "LIST-001"}, [BAR])


# --- Preparing -----------------------------------------------------------


def test_an_estimate_is_named_after_its_voucher(manager):
    data = {"header": {"voucher_no": "V/002 a"}, "items": []}

    payload = manager.estimate_payload(data)

    assert payload.report.left == "Voucher: V/002 a"
    assert payload.title == "Print Preview - Estimate V/002 a"
    assert payload.file_name == "Estimate-V-002-a.pdf"


def test_a_bar_list_is_named_after_its_number(manager):
    payload = _bar_list_payload(manager)

    assert payload.report.left == "List ID: LIST-001"
    assert payload.report.sections[0].rows == (("1", "10.00", "125.50", "12.55"),)
    assert payload.title == "Print Preview - List LIST-001"
    assert payload.file_name == "Silver-Bar-List-LIST-001.pdf"
    assert payload.with_tunch is None


def test_the_tunch_column_opens_as_it_was_left(qt_app, settings_stub):
    get_app_settings().set("print/show_tunch", True)

    payload = _estimate_payload(PrintManager())

    assert "Tunch" in report_text(payload.report)
    hidden = payload.with_tunch(False)
    assert "Tunch" not in report_text(hidden.report)
    assert hidden.title == payload.title
    assert "Tunch" in report_text(hidden.with_tunch(True).report)


def test_the_saved_page_is_used(qt_app, settings_stub):
    settings = get_app_settings()
    settings.set("print/orientation", "Portrait")
    settings.set("print/page_size", "Counter Slip")
    settings.set("print/page_size_name", "Counter Slip")
    settings.set("print/page_width_mm", 120.0)
    settings.set("print/page_height_mm", 190.0)

    layout = PrintManager().printer.pageLayout()

    size = layout.pageSize().size(QPageSize.Unit.Millimeter)
    assert layout.orientation() == QPageLayout.Orientation.Portrait
    assert layout.pageSize().name() == "Counter Slip"
    assert (size.width(), size.height()) == (120.0, 190.0)


def test_a_chosen_print_font_is_kept_for_every_report(qt_app, settings_stub):
    chosen = QFont("Courier New")
    chosen.setPointSizeF(12.5)
    chosen.setBold(True)
    manager = PrintManager()

    manager.set_print_font(chosen)

    for font in (manager.print_font, PrintManager().print_font):
        assert font.family() == "Courier New"
        assert font.pointSizeF() == pytest.approx(12.5)
        assert font.bold()


# --- Printing ------------------------------------------------------------


def test_quick_print_prints_the_whole_report(manager, tmp_path):
    outcome = manager.quick_print(_estimate_payload(manager))

    assert outcome.status is PrintOutputStatus.SUCCESS
    text = "\n".join(page.text for page in read_pdf(tmp_path / "printed.pdf"))
    assert "Voucher: EST-PARITY-001" in text
    assert "GRAND TOTAL" in text


def test_quick_print_stops_when_the_printer_cannot_be_used(manager, monkeypatch):
    monkeypatch.setattr(
        print_manager, "quick_print_problem", lambda _printer: "No printer."
    )
    painted = []
    monkeypatch.setattr(manager, "paint", lambda *args: painted.append(args))

    outcome = manager.quick_print(_bar_list_payload(manager))

    assert outcome.status is PrintOutputStatus.VALIDATION_FAILED
    assert outcome.message == "No printer."
    assert painted == []


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (QPrinter.PrinterState.Aborted, PrintOutputStatus.CANCELLED),
        (QPrinter.PrinterState.Error, PrintOutputStatus.FAILED),
    ],
)
def test_a_print_the_printer_gave_up_is_no_success(
    manager, monkeypatch, state, expected
):
    monkeypatch.setattr(manager.printer, "printerState", lambda: state)

    outcome = manager.quick_print(_bar_list_payload(manager))

    assert outcome.status is expected
    assert not outcome.succeeded


def test_an_unexpected_printing_problem_is_reported(manager, monkeypatch):
    def break_down(*_args):
        raise RuntimeError("offline")

    monkeypatch.setattr(manager, "paint", break_down)

    outcome = manager.quick_print(_bar_list_payload(manager))

    assert outcome.status is PrintOutputStatus.FAILED
    assert "Could not send the document to the printer" in outcome.message


@pytest.mark.parametrize(
    ("at_print", "reason"),
    [
        ((), "is no longer available"),
        (("Counter Printer",), "Close it and open it again"),
    ],
    ids=["still missing", "reconnected"],
)
def test_quick_print_never_goes_to_a_printer_other_than_the_saved_one(
    qt_app, settings_stub, monkeypatch, at_print, reason
):
    # Qt answers an unknown printer name by quietly using another printer.
    fallback = QPrinter().printerName() or "Other Printer"
    connected = {fallback}
    monkeypatch.setattr(
        "silverestimate.ui.print_page_settings.available_printer_names",
        lambda: connected,
    )
    get_app_settings().set("print/default_printer", "Counter Printer")
    manager = PrintManager()
    painted = []
    monkeypatch.setattr(manager, "paint", lambda *args: painted.append(args))

    connected.update(at_print)
    outcome = manager.quick_print(_bar_list_payload(manager))

    assert outcome.status is PrintOutputStatus.VALIDATION_FAILED
    assert "'Counter Printer'" in outcome.message
    assert reason in outcome.message
    assert painted == []
    assert get_app_settings().read("print/default_printer") == "Counter Printer"


# --- PDF files -----------------------------------------------------------


@pytest.mark.parametrize("prepare", [_estimate_payload, _bar_list_payload])
def test_a_report_that_does_not_fit_leaves_no_print_and_no_file(
    manager, tmp_path, prepare
):
    manager.print_font = QFont("Arial", 90)
    payload = prepare(manager)

    for outcome in (
        manager.quick_print(payload),
        manager.export_pdf(payload, str(tmp_path / "exported.pdf")),
    ):
        assert outcome.status is PrintOutputStatus.FAILED
        assert "too small" in outcome.message
        assert "smaller print font" in outcome.message
    assert list(tmp_path.iterdir()) == []


def test_a_pdf_replaces_the_old_file_only_once_it_is_finished(
    manager, tmp_path, monkeypatch
):
    target = tmp_path / "estimate.pdf"
    target.write_bytes(b"old file")
    paint = manager.paint
    during = []

    def watch(printer, payload):
        paint(printer, payload)
        during.append((Path(printer.outputFileName()), target.read_bytes()))

    monkeypatch.setattr(manager, "paint", watch)

    # The ending is added where it was left out.
    outcome = manager.export_pdf(
        _estimate_payload(manager), str(target.with_suffix(""))
    )

    assert outcome.status is PrintOutputStatus.SUCCESS
    assert outcome.output_path == str(target)
    assert during[0][0] != target
    assert during[0][1] == b"old file"
    assert "ESTIMATE SLIP" in read_pdf(target)[0].text
    assert list(tmp_path.iterdir()) == [target]


def test_a_pdf_has_the_page_of_the_preview(manager, tmp_path):
    manager.printer.setPageOrientation(QPageLayout.Orientation.Portrait)
    manager.printer.setPageSize(QPageSize(QPageSize.PageSizeId.A5))

    manager.export_pdf(_bar_list_payload(manager), str(tmp_path / "list.pdf"))

    page = read_pdf(tmp_path / "list.pdf")[0]
    assert (round(page.width), round(page.height)) == (420, 595)


@pytest.mark.parametrize(
    ("problem", "hint"),
    [
        (None, "Choose a different location"),
        (PermissionError("in use"), "open in another program"),
    ],
    ids=["empty file", "locked file"],
)
def test_a_failed_export_keeps_the_old_file(
    manager, tmp_path, monkeypatch, problem, hint
):
    target = tmp_path / "estimate.pdf"
    target.write_bytes(b"old file")

    def paint_nothing(*_args):
        if problem is not None:
            raise problem

    monkeypatch.setattr(manager, "paint", paint_nothing)

    outcome = manager.export_pdf(_estimate_payload(manager), str(target))

    assert outcome.status is PrintOutputStatus.FAILED
    assert hint in outcome.message
    assert target.read_bytes() == b"old file"
    assert list(tmp_path.iterdir()) == [target]


def test_a_pdf_for_a_missing_folder_is_refused_with_the_reason(manager, tmp_path):
    outcome = manager.export_pdf(
        _estimate_payload(manager), str(tmp_path / "gone" / "estimate.pdf")
    )

    assert outcome.status is PrintOutputStatus.FAILED
    assert "folder may no longer exist" in outcome.message
