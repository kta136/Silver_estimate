"""The saved printer and page, and the check before printing without asking."""

from dataclasses import replace

import pytest
from PySide6.QtGui import QPageLayout, QPageSize
from PySide6.QtPrintSupport import QPrinter

from silverestimate.infrastructure.settings import SettingsKey, get_app_settings
from silverestimate.ui import print_page_settings
from silverestimate.ui.print_page_settings import (
    PrintPageSettings,
    load_print_page_settings,
    printer_page_settings,
    quick_print_problem,
    save_print_page_changes,
    set_up_printer,
)

SLIP = PrintPageSettings(
    margins=(6, 7, 8, 9),
    page_size="Counter Slip",
    page_width_mm=120.0,
    page_height_mm=190.0,
    orientation="Portrait",
)


def _saved():
    settings = get_app_settings()
    return {
        key: settings.read(key)
        for key in SettingsKey
        if key.startswith("print/") and settings.contains(key)
    }


def test_nothing_saved_gives_the_defaults(settings_stub):
    assert load_print_page_settings(get_app_settings()) == PrintPageSettings()


@pytest.mark.parametrize("page_size", ["Thermal 80mm", "Custom"])
def test_retired_receipt_paper_opens_as_a4(settings_stub, page_size):
    settings = get_app_settings()
    settings.set("print/page_size", page_size)
    settings.set("print/page_size_name", "Thermal 80mm")
    settings.set("print/page_width_mm", 79.5)
    settings.set("print/page_height_mm", 200.0)

    assert load_print_page_settings(settings).paper == ("A4", 0.0, 0.0)


def test_only_what_changed_is_saved(settings_stub):
    settings = get_app_settings()
    before = PrintPageSettings()

    save_print_page_changes(settings, before, before)
    assert _saved() == {}

    save_print_page_changes(settings, before, replace(before, margins=(1, 2, 3, 4)))
    assert _saved() == {"print/margins": "1,2,3,4"}


def test_a_custom_paper_is_kept_with_its_size_until_a_usual_one_is_chosen(
    settings_stub,
):
    settings = get_app_settings()

    save_print_page_changes(settings, PrintPageSettings(), SLIP)
    assert load_print_page_settings(settings) == SLIP

    save_print_page_changes(settings, SLIP, replace(SLIP, page_size="A5"))
    assert load_print_page_settings(settings).paper == ("A5", 0.0, 0.0)
    assert not settings.contains("print/page_width_mm")
    assert not settings.contains("print/page_height_mm")


@pytest.mark.parametrize("page", [PrintPageSettings(), SLIP], ids=["A4", "slip"])
def test_a_printer_takes_the_saved_page_and_gives_it_back(qt_app, page):
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)

    set_up_printer(printer, page)

    assert printer_page_settings(printer) == page
    assert printer.pageLayout().isEquivalentTo(page.qt_page_layout())


def test_a_page_layout_can_be_made_without_a_printer():
    layout = SLIP.qt_page_layout()

    size = layout.pageSize().size(QPageSize.Unit.Millimeter)
    assert (size.width(), size.height()) == (120.0, 190.0)
    assert layout.orientation() == QPageLayout.Orientation.Portrait


@pytest.mark.parametrize(
    ("connected", "saved", "current", "problem"),
    [
        (["Counter"], "Counter", "Counter", ""),
        (["Counter"], "", "Counter", ""),
        ([], "Counter", "Counter", "No printers are available"),
        (["Office"], "Counter", "Office", "'Counter' is no longer available"),
        (["Office"], "", "Counter", "'Counter' is no longer available"),
        (["Counter", "Office"], "Counter", "Office", "Close it and open it again"),
        (["Office"], "", "", "No default printer"),
    ],
)
def test_the_check_before_printing_names_the_problem(
    qt_app, settings_stub, monkeypatch, connected, saved, current, problem
):
    monkeypatch.setattr(
        print_page_settings, "available_printer_names", lambda: set(connected)
    )

    class NoDefault:
        @staticmethod
        def defaultPrinter():
            return NoDefault()

        def printerName(self):
            return ""

    monkeypatch.setattr(print_page_settings, "QPrinterInfo", NoDefault)
    if saved:
        get_app_settings().set("print/default_printer", saved)
    printer = QPrinter()
    monkeypatch.setattr(printer, "printerName", lambda: current)

    message = quick_print_problem(printer)

    assert problem in message
    assert bool(message) is bool(problem)
