import os
from copy import deepcopy
from pathlib import Path

import pytest
from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QFont, QFontDatabase, QPageLayout, QPageSize
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPrintSupport import QPrinter

from silverestimate.infrastructure.settings import get_app_settings
from silverestimate.ui.estimate_print_document import EstimatePrintDocument
from silverestimate.ui.print_manager import PrintManager
from silverestimate.ui.print_preview_output import (
    PrintOutputService,
    PrintOutputStatus,
)
from silverestimate.ui.silver_bar_print_document import SilverBarListPrintDocument
from tests.factories import multi_section_print_estimate


class _DbStub:
    pass


def _modern_layout(manager: PrintManager, estimate_data):
    document = EstimatePrintDocument.from_mapping(estimate_data)
    return manager._estimate_renderer.build_modern_layout(document)


def _render_estimate_pdf(
    manager: PrintManager,
    estimate_data,
    output_path,
    *,
    page_layout: QPageLayout | None = None,
) -> None:
    _ensure_print_test_font()
    payload = manager.build_estimate_preview_payload(
        estimate_data["header"]["voucher_no"],
        estimate_data=estimate_data,
    )
    assert payload is not None
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(output_path))
    printer.setPageLayout(page_layout or manager.printer.pageLayout())
    manager._render_document(printer, payload.document)


def _render_document_pdf(
    manager: PrintManager,
    document,
    output_path,
    *,
    page_layout: QPageLayout | None = None,
) -> None:
    _ensure_print_test_font()
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(output_path))
    printer.setPageLayout(page_layout or manager.printer.pageLayout())
    manager._render_document(printer, document)


def _ensure_print_test_font() -> None:
    windows_dir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    font_dir = windows_dir / "Fonts"
    families = set(QFontDatabase.families())
    font_files = ()
    if "Arial" not in families:
        font_files += ("arial.ttf", "arialbd.ttf")
    if "Courier New" not in families:
        font_files += ("cour.ttf", "courbd.ttf")
    for filename in font_files:
        font_path = font_dir / filename
        if font_path.exists():
            QFontDatabase.addApplicationFont(str(font_path))


def _pdf_pages(output_path) -> tuple[tuple[str, ...], QPdfDocument]:
    document = QPdfDocument(None)
    assert document.load(str(output_path)) == QPdfDocument.Error.None_
    pages = tuple(
        document.getAllText(index).text() for index in range(document.pageCount())
    )
    return pages, document


def _long_estimate_data(item_count: int = 60):
    estimate_data = multi_section_print_estimate()
    template = estimate_data["items"][0]
    rows = []
    for index in range(1, item_count + 1):
        item = deepcopy(template)
        item["item_code"] = f"LONG{index:03d}"
        item["item_name"] = f"Long Regular Item {index:03d} with descriptive name"
        rows.append(item)
    estimate_data["items"] = rows
    return estimate_data


def test_estimate_modern_layout_uses_requested_column_precision(qt_app, settings_stub):
    manager = PrintManager(_DbStub(), print_font=QFont("Courier New", 8))
    estimate_data = {
        "header": {
            "voucher_no": "V-001",
            "date": "2026-02-13",
            "silver_rate": 10.1,
            "note": "",
            "last_balance_silver": 0.0,
            "last_balance_amount": 0.0,
        },
        "items": [
            {
                "item_name": "Chain",
                "gross": 12.34,
                "poly": 5.0,
                "net_wt": 7.34,
                "purity": 92.5,
                "wage_rate": 0.0,
                "pieces": 11,
                "fine": 1.23,
                "wage": 100.2,
                "is_return": 0,
                "is_silver_bar": 0,
            }
        ],
    }

    layout = _modern_layout(manager, estimate_data)
    lines = layout.lines
    rendered = layout.normalized_text()
    item_line = next(line for line in lines if "Chain" in line)
    total_line = next(line for line in lines if "TOTAL" in line)
    final_line = next(line for line in lines if "Total Fine Weight (g):" in line)

    assert "12.34" in item_line
    assert item_line.split(" | ")[3] == "5"
    assert "7.34" in item_line
    assert "92.50" in item_line
    assert "11" in item_line
    assert "1.23" in item_line
    assert "100.20" in item_line

    assert "12.34" in total_line
    assert total_line.split(" | ")[3] == "5"
    assert "7.34" in total_line
    assert "1.23" in total_line
    assert "100.20" in total_line

    assert "Total Fine Weight (g): 1.23" in final_line
    assert "Total Lbr Amt (₹): 100" in rendered
    assert "Silver Value (₹): 12" in rendered
    assert "GRAND TOTAL (₹): 113" in rendered


def test_estimate_modern_layout_rounds_summary_amounts_to_whole_rupees(
    qt_app, settings_stub
):
    manager = PrintManager(_DbStub(), print_font=QFont("Courier New", 8))
    estimate_data = {
        "header": {
            "voucher_no": "V-005",
            "date": "2026-02-13",
            "silver_rate": 10.1,
            "note": "",
            "last_balance_silver": 0.27,
            "last_balance_amount": 50.54,
        },
        "items": [
            {
                "item_name": "Chain",
                "gross": 1.54,
                "poly": 0.04,
                "net_wt": 1.5,
                "purity": 92.54,
                "wage_rate": 10.04,
                "pieces": 1,
                "fine": 1.23,
                "wage": 100.24,
                "is_return": 0,
                "is_silver_bar": 0,
            }
        ],
    }

    layout = _modern_layout(manager, estimate_data)
    lines = layout.lines
    rendered = layout.normalized_text()
    item_line = next(line for line in lines if "Chain" in line)
    total_line = next(line for line in lines if "TOTAL" in line)
    final_line = next(line for line in lines if "Total Fine Weight (g):" in line)

    assert "1.54" in item_line
    assert "0.04" in item_line
    assert "1.50" in item_line
    assert "92.54" in item_line
    assert "1" in item_line
    assert "1.23" in item_line
    assert "100.24" in item_line

    assert "1.54" in total_line
    assert "1.50" in total_line
    assert "1.23" in total_line
    assert "100.24" in total_line

    assert "Silver: 0.27 g | Amount: ₹ 50.54" in rendered
    assert "Total Fine Weight (g): 1.50" in final_line
    assert "Total Lbr Amt (₹): 151" in rendered
    assert "Silver Value (₹): 15" in rendered
    assert "GRAND TOTAL (₹): 166" in rendered


def test_build_estimate_preview_payload_uses_modern_layout(qt_app, settings_stub):
    manager = PrintManager(_DbStub(), print_font=QFont("Courier New", 8))
    estimate_data = {
        "header": {
            "voucher_no": "V-002",
            "date": "2026-02-13",
            "silver_rate": 0.0,
            "note": "",
            "last_balance_silver": 0.0,
            "last_balance_amount": 0.0,
        },
        "items": [],
    }

    payload = manager.build_estimate_preview_payload(
        "V-002",
        estimate_data=estimate_data,
    )

    assert payload is not None
    assert isinstance(payload.document, EstimatePrintDocument)
    assert payload.document.header.voucher_no == "V-002"
    assert payload.title == "Print Preview - Estimate V-002"
    assert payload.document_kind == "estimate"
    assert payload.identifier == "V-002"
    assert payload.suggested_filename == "Estimate-V-002.pdf"


def test_estimate_payload_uses_remembered_tunch_visibility(qt_app, settings_stub):
    get_app_settings().setValue("print/show_tunch", True)
    manager = PrintManager(_DbStub(), print_font=QFont("Courier New", 8))
    estimate_data = {
        "header": {
            "voucher_no": "V-TUNCH",
            "date": "2026-07-19",
            "silver_rate": 0.0,
        },
        "items": [],
    }

    payload = manager.build_estimate_preview_payload(
        "V-TUNCH",
        estimate_data=estimate_data,
    )

    assert payload is not None
    assert payload.show_tunch is True
    assert payload.document.show_tunch is True
    assert payload.tunch_visibility_factory is not None

    hidden_payload = payload.tunch_visibility_factory(False)
    assert hidden_payload is not None
    assert hidden_payload.show_tunch is False
    assert hidden_payload.document.show_tunch is False


def test_show_preview_delegates_to_preview_dialog(qt_app, settings_stub):
    manager = PrintManager(_DbStub(), print_font=QFont("Courier New", 8))
    calls = []

    manager._preview_controller.open_preview = lambda payload, parent_widget=None: (
        calls.append((payload, parent_widget))
    )

    payload = manager.build_estimate_preview_payload(
        "V-003",
        estimate_data={
            "header": {
                "voucher_no": "V-003",
                "date": "2026-02-13",
                "silver_rate": 0.0,
                "note": "",
                "last_balance_silver": 0.0,
                "last_balance_amount": 0.0,
            },
            "items": [],
        },
    )
    assert payload is not None

    manager.show_preview(payload, parent_widget="parent")

    assert calls == [(payload, "parent")]


def test_build_silver_bar_list_preview_payload_uses_typed_document(
    qt_app, settings_stub
):
    manager = PrintManager(_DbStub(), print_font=QFont("Courier New", 8))

    payload = manager.build_silver_bar_list_preview_payload(
        {"list_identifier": "LIST-010", "list_note": "Typed report"},
        [{"bar_id": 1, "weight": 10, "purity": 99, "fine_weight": 9.9}],
    )

    assert payload is not None
    assert isinstance(payload.document, SilverBarListPrintDocument)
    assert payload.document.list_identifier == "LIST-010"
    assert payload.document.list_note == "Typed report"
    assert payload.document.bars[0].fine_weight == pytest.approx(9.9)
    assert payload.title == "Print Preview - List LIST-010"
    assert payload.document_kind == "silver_bar_list"
    assert payload.suggested_filename == "Silver-Bar-List-LIST-010.pdf"


def test_direct_list_painter_repeats_headers_and_keeps_total_with_rows(
    qt_app,
    settings_stub,
    tmp_path,
):
    del qt_app, settings_stub
    manager = PrintManager(_DbStub(), print_font=QFont("Arial", 10))
    bars = [
        {
            "bar_id": index,
            "weight": 100 + index,
            "purity": 99.5,
            "fine_weight": 99.5 + index,
        }
        for index in range(1, 151)
    ]
    document = SilverBarListPrintDocument.from_rows(
        {"list_identifier": "LIST-075", "list_note": "Long list"},
        bars,
    )
    output_path = tmp_path / "modern-silver-bar-list.pdf"
    page_layout = QPageLayout(
        QPageSize(QPageSize.PageSizeId.A4),
        QPageLayout.Orientation.Portrait,
        QMarginsF(10, 10, 10, 10),
        QPageLayout.Unit.Millimeter,
    )

    _render_document_pdf(
        manager,
        document,
        output_path,
        page_layout=page_layout,
    )
    pages, pdf = _pdf_pages(output_path)

    assert pdf.pageCount() >= 2
    assert all("SILVER BAR LIST DETAILS" in page for page in pages)
    assert all("List ID: LIST-075" in page for page in pages)
    assert all("Fine Wt (g)" in page for page in pages)
    assert any("SILVER BARS (continued)" in page for page in pages[1:])
    assert all("TOTAL (150)" not in page for page in pages[:-1])
    assert "250.00" in pages[-1]
    assert "TOTAL (150)" in pages[-1]


def test_direct_empty_list_painter_handles_custom_page_and_large_font(
    qt_app,
    settings_stub,
    tmp_path,
):
    del qt_app, settings_stub
    manager = PrintManager(_DbStub(), print_font=QFont("Arial", 11))
    document = SilverBarListPrintDocument.from_rows(
        {"list_identifier": "LIST-EMPTY", "list_note": ""},
        [],
    )
    output_path = tmp_path / "modern-empty-silver-bar-list.pdf"
    page_layout = QPageLayout(
        QPageSize(
            QSizeF(120.0, 190.0),
            QPageSize.Unit.Millimeter,
            "Counter Slip",
        ),
        QPageLayout.Orientation.Portrait,
        QMarginsF(6, 6, 6, 6),
        QPageLayout.Unit.Millimeter,
    )

    _render_document_pdf(
        manager,
        document,
        output_path,
        page_layout=page_layout,
    )
    pages, pdf = _pdf_pages(output_path)
    rendered = "\n".join(pages)

    assert pdf.pageCount() == 1
    assert "SILVER BAR LIST DETAILS" in rendered
    assert "List ID: LIST-EMPTY" in rendered
    assert "Note: N/A" in rendered
    assert "-- No bars assigned --" in rendered
    assert "TOTAL (0)" in rendered
    assert "Created:" not in rendered
    assert "Printed:" not in rendered
    assert "Bar Number" not in rendered
    assert "Status" not in rendered


def test_print_manager_preserves_portrait_orientation(qt_app, settings_stub):
    del qt_app, settings_stub
    settings = get_app_settings()
    settings.setValue("print/orientation", "Portrait")

    manager = PrintManager(_DbStub(), print_font=QFont("Courier New", 8))

    assert (
        manager.printer.pageLayout().orientation() == QPageLayout.Orientation.Portrait
    )


def test_print_manager_uses_persisted_custom_page_size(qt_app, settings_stub):
    del qt_app, settings_stub
    settings = get_app_settings()
    settings.setValue("print/page_size", "Counter Slip")
    settings.setValue("print/page_size_name", "Counter Slip")
    settings.setValue("print/page_width_mm", 120.0)
    settings.setValue("print/page_height_mm", 190.0)

    manager = PrintManager(_DbStub(), print_font=QFont("Courier New", 8))
    page_size = manager.printer.pageLayout().pageSize()

    assert page_size.name() == "Counter Slip"
    assert page_size.size(QPageSize.Unit.Millimeter).width() == 120.0
    assert page_size.size(QPageSize.Unit.Millimeter).height() == 190.0


def test_preview_print_font_change_updates_manager_and_persists(
    qt_app,
    settings_stub,
):
    del qt_app, settings_stub
    active_font = QFont("Arial", 8)
    manager = PrintManager(_DbStub(), print_font=active_font)
    selected_font = QFont("Arial", 12)
    selected_font.setPointSizeF(12.5)
    selected_font.setBold(True)

    manager._set_print_font(selected_font)

    settings = get_app_settings()
    assert manager.print_font.family() == "Arial"
    assert manager.print_font.pointSizeF() == pytest.approx(12.5)
    assert manager.print_font.bold()
    assert settings.value("font/family") == "Arial"
    assert settings.value("font/size_float") == 12.5
    assert settings.value("font/bold") is True


def test_a_font_chosen_in_one_report_applies_to_the_other_at_once(
    qt_app, settings_stub
):
    del qt_app, settings_stub
    # The main window keeps the font it started with and passes it for estimates;
    # bar lists pass none.
    font_at_startup = QFont("Arial", 8)
    chosen = QFont("Courier New", 12)
    chosen.setBold(True)

    PrintManager(_DbStub())._set_print_font(chosen)

    for manager in (
        PrintManager(_DbStub(), print_font=font_at_startup),
        PrintManager(_DbStub()),
    ):
        assert manager.print_font.family() == "Courier New"
        assert manager.print_font.pointSizeF() == pytest.approx(12)
        assert manager.print_font.bold()


def _bar_list_document(count: int = 3) -> SilverBarListPrintDocument:
    return SilverBarListPrintDocument.from_rows(
        {"list_identifier": "LIST-001", "list_note": ""},
        [{"weight": 10, "purity": 99, "fine_weight": 9.9}] * count,
    )


def test_painting_a_bar_list_leaves_the_printer_margins_alone(
    qt_app, settings_stub, tmp_path
):
    del qt_app, settings_stub
    _ensure_print_test_font()
    manager = PrintManager(_DbStub(), print_font=QFont("Arial", 8))
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(tmp_path / "bar-list-margins.pdf"))
    printer.setPageMargins(QMarginsF(10, 11, 12, 13), QPageLayout.Unit.Millimeter)

    manager._render_document(printer, _bar_list_document())

    margins = printer.pageLayout().margins(QPageLayout.Unit.Millimeter)
    assert [
        round(value, 2)
        for value in (margins.left(), margins.top(), margins.right(), margins.bottom())
    ] == [10, 11, 12, 13]


@pytest.mark.parametrize("report", ["estimate", "bar list"])
def test_a_report_that_does_not_fit_prints_nothing_and_says_why(
    qt_app, settings_stub, tmp_path, report
):
    del qt_app, settings_stub
    _ensure_print_test_font()
    manager = PrintManager(_DbStub(), print_font=QFont("Arial", 90))
    if report == "estimate":
        payload = manager.build_estimate_preview_payload(
            "EST-PARITY-001", estimate_data=multi_section_print_estimate()
        )
    else:
        payload = manager.build_silver_bar_list_preview_payload(
            {"list_identifier": "LIST-001", "list_note": ""},
            [{"weight": 10, "purity": 99, "fine_weight": 9.9}],
        )
    assert payload is not None
    output_path = tmp_path / "refused.pdf"
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(output_path))
    service = PrintOutputService(
        printer=printer,
        render_document=manager._render_document,
        printer_validator=lambda _printer: (True, ""),
    )

    printed = service.quick_print(payload)
    exported = service.export_pdf(payload, str(tmp_path / "exported.pdf"))

    for outcome in (printed, exported):
        assert outcome.status is PrintOutputStatus.FAILED
        assert "too small" in outcome.message
        assert "smaller print font" in outcome.message
    assert not output_path.exists()
    assert list(tmp_path.iterdir()) == []


def _quick_print_with_saved_printer(monkeypatch, *, at_start, at_print):
    """Quick print a bar list; ``at_*`` are the printers connected at each step.

    Returns the outcome and the documents painted. Nothing reaches a printer.
    """
    connected = set(at_start)
    monkeypatch.setattr(
        "silverestimate.ui.print_page_settings.available_printer_names",
        lambda: connected,
    )
    get_app_settings().setValue("print/default_printer", "Counter Printer")
    manager = PrintManager(_DbStub())
    painted = []
    manager._render_document = lambda _printer, document: painted.append(document)
    payload = manager.build_silver_bar_list_preview_payload(
        {"list_identifier": "LIST-001", "list_note": ""}, []
    )
    assert payload is not None
    connected.clear()
    connected.update(at_print)
    return manager.quick_print(payload), painted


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
    del qt_app, settings_stub
    fallback = QPrinter().printerName() or "Other Printer"

    outcome, painted = _quick_print_with_saved_printer(
        monkeypatch, at_start={fallback}, at_print={fallback, *at_print}
    )

    assert outcome.status is PrintOutputStatus.VALIDATION_FAILED
    assert "'Counter Printer'" in outcome.message
    assert reason in outcome.message
    assert painted == []
    assert get_app_settings().value("print/default_printer") == "Counter Printer"


def test_direct_estimate_painter_writes_readable_pdf(
    qt_app,
    settings_stub,
    tmp_path,
):
    del qt_app, settings_stub
    font = QFont("Courier New", 7)
    manager = PrintManager(_DbStub(), print_font=font)
    output_path = tmp_path / "modern-estimate-direct.pdf"

    _render_estimate_pdf(manager, multi_section_print_estimate(), output_path)
    pages, document = _pdf_pages(output_path)
    rendered = "\n".join(pages)

    assert document.pageCount() >= 1
    assert "ESTIMATE SLIP" in rendered
    assert "Gross" in rendered
    assert "Net" in rendered
    assert "S.Per%" not in rendered
    assert "%" in rendered
    assert "SILVER BARS" in rendered
    assert "Quantity" not in rendered
    assert "Gross (g)" in rendered
    assert "/Doz." not in rendered
    assert "GOODS NOT RETURNABLE" not in rendered


def test_modern_estimate_painter_uses_minimum_bottom_margin(
    qt_app,
    settings_stub,
    tmp_path,
):
    del qt_app, settings_stub
    manager = PrintManager(_DbStub(), print_font=QFont("Arial", 8))
    payload = manager.build_estimate_preview_payload(
        "EST-PARITY-001",
        estimate_data=multi_section_print_estimate(),
    )
    assert payload is not None

    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(tmp_path / "modern-minimum-bottom-margin.pdf"))
    printer.setPageLayout(
        QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4),
            QPageLayout.Orientation.Landscape,
            QMarginsF(10, 3, 12, 15),
            QPageLayout.Unit.Millimeter,
        )
    )

    manager._render_document(printer, payload.document)

    margins = printer.pageLayout().margins(QPageLayout.Unit.Millimeter)
    assert margins.left() == pytest.approx(10)
    assert margins.top() == pytest.approx(3)
    assert margins.right() == pytest.approx(12)
    assert margins.bottom() == pytest.approx(15)


def test_direct_estimate_painter_repeats_headers_and_keeps_summary_with_rows(
    qt_app,
    settings_stub,
    tmp_path,
):
    del qt_app, settings_stub
    font = QFont("Arial", 8)
    manager = PrintManager(_DbStub(), print_font=font)
    estimate_data = _long_estimate_data()
    output_path = tmp_path / "modern-estimate-multipage.pdf"
    page_layout = QPageLayout(
        QPageSize(QPageSize.PageSizeId.A4),
        QPageLayout.Orientation.Landscape,
        QMarginsF(10, 10, 10, 10),
        QPageLayout.Unit.Millimeter,
    )

    _render_estimate_pdf(
        manager,
        estimate_data,
        output_path,
        page_layout=page_layout,
    )
    pages, document = _pdf_pages(output_path)

    assert document.pageCount() >= 2
    assert document.pagePointSize(0).width() > document.pagePointSize(0).height()
    assert all("Voucher: EST-PARITY-001" in page for page in pages)
    assert all("GOODS NOT RETURNABLE" not in page for page in pages)
    assert all("Page " not in page for page in pages)
    assert any("REGULAR GOODS (continued)" in page for page in pages[1:])
    assert "Long Regular Item 060" in pages[-1]
    assert "TOTAL" in pages[-1]
    assert "GRAND TOTAL" in pages[-1]


def test_direct_estimate_painter_elides_long_names_without_clipping(
    qt_app,
    settings_stub,
    tmp_path,
):
    del qt_app, settings_stub
    font = QFont("Arial", 8)
    manager = PrintManager(_DbStub(), print_font=font)
    estimate_data = multi_section_print_estimate()
    long_name = "Very long item name " + "with extra detail " * 20
    estimate_data["items"][0]["item_name"] = long_name
    output_path = tmp_path / "modern-estimate-long-name.pdf"

    _render_estimate_pdf(manager, estimate_data, output_path)
    pages, _document = _pdf_pages(output_path)
    rendered = "\n".join(pages)

    assert long_name not in rendered
    assert "Very long item name" in rendered
    assert "TOTAL" in rendered


def test_direct_estimate_painter_handles_portrait_and_large_font(
    qt_app,
    settings_stub,
    tmp_path,
):
    del qt_app, settings_stub
    font = QFont("Arial", 11)
    manager = PrintManager(_DbStub(), print_font=font)
    output_path = tmp_path / "modern-estimate-portrait-large-font.pdf"
    page_layout = QPageLayout(
        QPageSize(QPageSize.PageSizeId.A4),
        QPageLayout.Orientation.Portrait,
        QMarginsF(10, 10, 10, 10),
        QPageLayout.Unit.Millimeter,
    )

    _render_estimate_pdf(
        manager,
        multi_section_print_estimate(),
        output_path,
        page_layout=page_layout,
    )
    pages, document = _pdf_pages(output_path)

    assert document.pageCount() >= 1
    assert document.pagePointSize(0).height() > document.pagePointSize(0).width()
    assert "ESTIMATE SLIP" in pages[0]
    for label in (
        "Gross (g)",
        "Poly (g)",
        "Net Wt (g)",
        "Fine Wt (g)",
        "Purity (%)",
    ):
        assert label in pages[0]
    assert all("Date:" not in page for page in pages)
    assert "GRAND TOTAL" in pages[-1]


def test_direct_estimate_painter_handles_custom_page_size(
    qt_app,
    settings_stub,
    tmp_path,
):
    del qt_app, settings_stub
    font = QFont("Arial", 7)
    manager = PrintManager(_DbStub(), print_font=font)
    output_path = tmp_path / "modern-estimate-counter-slip.pdf"
    page_size = QPageSize(
        QSizeF(120.0, 190.0),
        QPageSize.Unit.Millimeter,
        "Counter Slip",
    )
    page_layout = QPageLayout(
        page_size,
        QPageLayout.Orientation.Portrait,
        QMarginsF(6, 6, 6, 6),
        QPageLayout.Unit.Millimeter,
    )

    _render_estimate_pdf(
        manager,
        multi_section_print_estimate(),
        output_path,
        page_layout=page_layout,
    )
    pages, document = _pdf_pages(output_path)
    point_size = document.pagePointSize(0)

    assert document.pageCount() >= 1
    assert 335.0 < point_size.width() < 345.0
    assert 535.0 < point_size.height() < 545.0
    assert "Voucher: EST-PARITY-001" in pages[0]
    assert "GRAND TOTAL" in pages[-1]
