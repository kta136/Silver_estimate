"""The print preview window. Nothing here reaches a printer."""

import pytest
from PySide6.QtCore import QEvent, QMarginsF, QPoint, QPointF, QSizeF, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QFont,
    QKeySequence,
    QPageLayout,
    QPageSize,
    QWheelEvent,
)
from PySide6.QtPrintSupport import (
    QAbstractPrintDialog,
    QPrintDialog,
    QPrintPreviewWidget,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGraphicsView,
    QMessageBox,
    QSpinBox,
    QToolBar,
    QToolButton,
    QWidget,
)

from silverestimate.infrastructure.settings import SettingsKey, get_app_settings
from silverestimate.ui import print_manager, print_preview
from silverestimate.ui.print_manager import (
    PrintManager,
    PrintOutputOutcome,
    PrintOutputStatus,
)
from silverestimate.ui.print_preview import PrintPreviewDialog
from tests.factories import multi_section_print_estimate
from tests.pdf_reader import read_pdf
from tests.print_support import MILLIMETER, ensure_print_fonts, report_text

ZoomMode = QPrintPreviewWidget.ZoomMode
PRINTED = PrintOutputOutcome(PrintOutputStatus.SUCCESS)
FAILED = PrintOutputOutcome(PrintOutputStatus.FAILED, "Out of paper.")
QUICK_PRINT = PrintManager.quick_print


@pytest.fixture
def manager(qt_app, settings_stub, monkeypatch):
    ensure_print_fonts()
    monkeypatch.setattr(
        PrintManager,
        "quick_print",
        lambda *_args: pytest.fail("This test did not expect a print"),
    )
    return PrintManager()


@pytest.fixture
def messages(monkeypatch):
    shown = []
    for kind in ("critical", "information"):
        monkeypatch.setattr(
            QMessageBox, kind, lambda *args, kind=kind: shown.append((kind, *args[1:]))
        )
    return shown


@pytest.fixture
def preview(qtbot, manager):
    preview = PrintPreviewDialog(manager, _estimate(manager), None)
    qtbot.addWidget(preview)
    return preview


def _estimate(manager, count=0):
    data = multi_section_print_estimate()
    data["items"] += [data["items"][0]] * count
    return manager.estimate_payload(data)


def _bar_list(manager):
    return manager.bar_list_payload(
        {"list_identifier": "LIST-001"},
        [{"weight": 10, "purity": 99, "fine_weight": 9.9}],
    )


def _saved():
    settings = get_app_settings()
    return {
        key: settings.read(key)
        for key in SettingsKey
        if key.startswith("print/") and settings.contains(key)
    }


def _show(monkeypatch, manager, payload, use=lambda preview: None, parent=None):
    """Run a real preview, let ``use`` act in it, then close it."""

    def run(preview):
        use(preview)
        if preview.isVisible():
            preview.reject()
        return preview.result()

    monkeypatch.setattr(PrintPreviewDialog, "exec", run)
    return manager.show_preview(payload, parent)


def _button(preview, text):
    return next(a for a in preview.toolbar.actions() if a.text() == text)


def _menu(preview):
    return preview.findChild(QToolButton, "PreviewMoreButton").menu()


def _margins(printer):
    margins = printer.pageLayout().margins(MILLIMETER)
    return [
        round(side)
        for side in (margins.left(), margins.top(), margins.right(), margins.bottom())
    ]


# --- The window ----------------------------------------------------------


def test_the_toolbar_holds_the_daily_buttons_and_the_menu_the_rest(preview):
    toolbar = preview.toolbar
    assert preview.findChildren(QToolBar) == [toolbar]
    names = [
        action.text() or toolbar.widgetForAction(action).objectName()
        for action in toolbar.actions()
        if not action.isSeparator()
    ]
    assert [name for name in names if name] == [
        "Print",
        "Export PDF",
        "PreviewOrientationCombo",
        "PreviewTunchCheckbox",
        "Fit Width",
        "Fit Page",
        "Zoom Out",
        "Zoom In",
        "PreviewZoomSpin",
        "PreviewPageNavigator",
        "PreviewMoreButton",
        "Close",
    ]
    assert [action.text() for action in _menu(preview).actions() if action.text()] == [
        "Printer Setup",
        "Page Setup",
        "Print Font",
        "Single Page",
        "Facing Pages",
        "All Pages",
        "First",
        "Prev",
        "Next",
        "Last",
        "Close",
    ]


def test_every_button_has_an_icon_a_caption_and_a_name(preview):
    for action in [*preview.toolbar.actions(), *_menu(preview).actions()]:
        if action.text():
            assert not action.icon().isNull(), action.text()
    for action in preview.toolbar.actions():
        button = preview.toolbar.widgetForAction(action)
        if isinstance(button, QToolButton):
            style = button.toolButtonStyle()
            assert style == Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            assert button.accessibleName() or button.text()


def test_only_an_estimate_offers_the_tunch_column(qtbot, manager):
    preview = PrintPreviewDialog(manager, _bar_list(manager), None)
    qtbot.addWidget(preview)

    assert preview.findChild(QCheckBox, "PreviewTunchCheckbox") is None
    assert "Print Font" in [action.text() for action in _menu(preview).actions()]


def test_a_narrow_preview_drops_captions_instead_of_hiding_buttons(qtbot, preview):
    toolbar = preview.toolbar

    def captions():
        beside = Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        return {
            action.text()
            for action in toolbar.actions()
            if action.text()
            and toolbar.widgetForAction(action).toolButtonStyle() == beside
        }

    preview.resize(1600, 700)
    preview.show()
    everything = captions()
    full_width = toolbar.sizeHint().width()
    assert {"Print", "Export PDF", "Fit Width", "Fit Page", "Close"} <= everything

    preview.resize(full_width - 1, 700)
    # The one that matters most keeps its words.
    assert "Print" in captions()
    assert captions().isdisjoint({"Export PDF", "Fit Width", "Fit Page", "Close"})
    assert toolbar.sizeHint().width() < full_width - 100

    preview.resize(1600, 700)
    assert captions() == everything


def test_a_closed_preview_is_deleted_with_its_timer(
    qtbot, qt_app, manager, monkeypatch
):
    screen = QWidget()
    qtbot.addWidget(screen)
    timers = []

    def look(preview):
        timer = next(t for t in preview.findChildren(QTimer) if t.interval() == 150)
        assert timer.isActive()
        preview.reject()
        timers.append(timer.isActive())

    for _ in range(3):
        _show(monkeypatch, manager, _estimate(manager), look, screen)
    qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    assert timers == [False] * 3
    assert screen.findChildren(PrintPreviewDialog) == []


# --- The page ------------------------------------------------------------


def test_the_preview_shows_every_page_and_turns_them(qtbot, manager):
    preview = PrintPreviewDialog(manager, _estimate(manager, count=120), None)
    qtbot.addWidget(preview)
    preview.show()
    preview.preview_widget.updatePreview()
    page = preview.findChild(QSpinBox, "PreviewPageSpin")
    pages = preview.preview_widget.pageCount()
    assert pages > 2
    assert page.maximum() == pages

    turned = []
    for name in ("Next", "Last", "Next", "Prev", "First", "Prev"):
        next(a for a in _menu(preview).actions() if a.text() == name).trigger()
        turned.append(preview.preview_widget.currentPage())
    assert turned == [2, pages, pages, pages - 1, 1, 1]

    page.setValue(2)
    assert preview.preview_widget.currentPage() == 2


def test_a_report_that_does_not_fit_shows_the_reason_on_the_page(
    preview, manager, monkeypatch
):
    written = []
    monkeypatch.setattr(
        print_preview, "paint_notice", lambda _printer, text: written.append(text)
    )
    manager.print_font = QFont("Arial", 90)

    preview.preview_widget.updatePreview()

    assert "too small" in written[0]
    assert "smaller print font" in written[0]


def test_the_tunch_box_changes_the_page_at_once(preview, manager, monkeypatch):
    shown = []
    monkeypatch.setattr(
        manager,
        "paint",
        lambda _printer, payload: shown.append("Tunch" in report_text(payload.report)),
    )
    box = preview.findChild(QCheckBox, "PreviewTunchCheckbox")

    box.setChecked(True)
    box.setChecked(False)

    assert shown == [True, False]


def test_the_bottom_margin_is_open_only_while_the_page_is_drawn(preview, manager):
    # Qt greys out what lies in the margins, and bar lists print into the bottom.
    manager.printer.setPageMargins(QMarginsF(10, 11, 12, 30), MILLIMETER)
    drawn = []
    preview.preview_widget.paintRequested.connect(
        lambda printer: drawn.append(_margins(printer))
    )

    preview.preview_widget.updatePreview()

    assert drawn[0][3] < 30
    assert _margins(manager.printer) == [10, 11, 12, 30]


# --- Keys and mouse ------------------------------------------------------


@pytest.fixture
def over_main_window(qtbot, manager):
    """A visible preview above a window with its own Ctrl+P."""
    window = QWidget()
    qtbot.addWidget(window)
    window.printed = []
    action = QAction("Main Print", window)
    action.setShortcut("Ctrl+P")
    action.triggered.connect(lambda: window.printed.append(True))
    window.addAction(action)
    window.show()
    preview = PrintPreviewDialog(manager, _estimate(manager, count=120), window)
    qtbot.addWidget(preview)
    preview.show()
    preview._refresh_and_focus()
    qtbot.waitUntil(preview.isActiveWindow)
    assert preview.preview_widget.isAncestorOf(QApplication.focusWidget()) or (
        QApplication.focusWidget() is preview.preview_widget
    )
    return window, preview


def test_ctrl_p_prints_the_preview_and_not_the_window_behind(
    qtbot, over_main_window, monkeypatch
):
    window, preview = over_main_window
    printed = []
    monkeypatch.setattr(
        PrintManager,
        "quick_print",
        lambda _, payload: printed.append(payload) or FAILED,
    )
    monkeypatch.setattr(QMessageBox, "critical", lambda *_args: None)
    assert _button(preview, "Print").shortcut() == QKeySequence("Ctrl+P")

    QTest.keyClick(
        preview.preview_widget, Qt.Key.Key_P, Qt.KeyboardModifier.ControlModifier
    )

    qtbot.waitUntil(lambda: len(printed) == 1)
    assert window.printed == []


def test_page_keys_turn_the_pages_while_the_page_has_the_focus(over_main_window):
    _window, preview = over_main_window
    view = preview.preview_widget
    seen = []
    for key in (Qt.Key.Key_PageDown, Qt.Key.Key_PageUp, Qt.Key.Key_End):
        QTest.keyClick(view, key)
        seen.append(view.currentPage())

    assert seen == [2, 1, view.pageCount()]


def test_the_wheel_zooms_with_ctrl_and_scrolls_without(over_main_window):
    _window, preview = over_main_window
    view = preview.preview_widget
    canvas = view.findChild(QGraphicsView)
    preview.resize(900, 500)
    view.fitToWidth()
    fitted = view.zoomFactor()

    def turn(angle, modifiers=Qt.KeyboardModifier.NoModifier):
        middle = QPointF(canvas.viewport().rect().center())
        event = QWheelEvent(
            middle,
            canvas.viewport().mapToGlobal(middle),
            QPoint(),
            QPoint(0, angle),
            Qt.MouseButton.NoButton,
            modifiers,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(canvas.viewport(), event)
        return view.zoomFactor()

    top = canvas.verticalScrollBar().value()
    assert turn(-120) == fitted
    assert canvas.verticalScrollBar().value() > top

    control = Qt.KeyboardModifier.ControlModifier
    assert turn(120, control) == pytest.approx(fitted * 1.1)
    assert turn(-120, control) == pytest.approx(fitted)
    for _ in range(60):
        turn(120, control)
    assert view.zoomFactor() == 5.0


# --- Zoom and other choices ----------------------------------------------


@pytest.mark.parametrize(
    ("saved", "mode"), [(None, ZoomMode.FitToWidth), (1.75, ZoomMode.CustomZoom)]
)
def test_a_preview_opens_at_the_saved_zoom_or_fits_the_width(
    qtbot, manager, saved, mode
):
    if saved is not None:
        get_app_settings().set("print/preview_zoom", saved)

    preview = PrintPreviewDialog(manager, _estimate(manager), None)
    qtbot.addWidget(preview)

    assert preview.preview_widget.zoomMode() == mode
    if saved is not None:
        assert preview.preview_widget.zoomFactor() == saved


def test_the_zoom_box_follows_the_page_and_sets_it(qtbot, preview):
    box = preview.findChild(QSpinBox, "PreviewZoomSpin")

    box.setValue(150)
    assert preview.preview_widget.zoomFactor() == 1.5

    preview.preview_widget.setZoomFactor(1.25)
    qtbot.waitUntil(lambda: box.value() == 125)


@pytest.mark.parametrize("zoom", [None, 1.25])
def test_closing_a_preview_saves_nothing_that_was_not_changed(
    manager, monkeypatch, zoom
):
    settings = get_app_settings()
    settings.set("print/default_printer", "Missing Printer")
    settings.set("print/margins", "10,2,10,2")
    if zoom is not None:
        settings.set("print/preview_zoom", zoom)
    before = _saved()
    # A printer that raises small margins to its own minimum.
    manager.printer.setPageMargins(QMarginsF(10, 6, 10, 6), MILLIMETER)

    outcome = _show(monkeypatch, manager, _estimate(manager))

    assert outcome.cancelled
    assert _saved() == before


def test_choices_made_in_a_preview_are_remembered(manager, monkeypatch):
    manager.printer.setPageOrientation(QPageLayout.Orientation.Landscape)

    def choose(preview):
        preview.findChild(QCheckBox, "PreviewTunchCheckbox").setChecked(True)
        preview.findChild(QSpinBox, "PreviewZoomSpin").setValue(150)
        preview.findChild(QComboBox, "PreviewOrientationCombo").setCurrentText(
            "Portrait"
        )

    _show(monkeypatch, manager, _estimate(manager), choose)

    assert _saved() == {
        "print/show_tunch": True,
        "print/preview_zoom": 1.5,
        "print/orientation": "Portrait",
    }
    assert PrintManager().show_tunch


def test_choosing_fit_width_replaces_a_saved_zoom(manager, monkeypatch):
    get_app_settings().set("print/preview_zoom", 1.75)

    _show(
        monkeypatch,
        manager,
        _estimate(manager),
        lambda preview: _button(preview, "Fit Width").trigger(),
    )

    assert _saved() == {}


def test_page_setup_saves_its_changes_and_updates_the_orientation_box(
    preview, manager, monkeypatch
):
    printer = manager.printer
    printer.setPageOrientation(QPageLayout.Orientation.Landscape)
    printer.setPageMargins(QMarginsF(10, 10, 10, 10), MILLIMETER)

    class PageSetup:
        def __init__(self, target, _parent):
            self.target = target

        def exec(self):
            self.target.setPageSize(
                QPageSize(
                    QSizeF(120.0, 190.0), QPageSize.Unit.Millimeter, "Counter Slip"
                )
            )
            self.target.setPageOrientation(QPageLayout.Orientation.Portrait)
            self.target.setPageMargins(QMarginsF(12, 13, 14, 15), MILLIMETER)
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(print_preview, "QPageSetupDialog", PageSetup)

    preview._set_up_page()

    orientation = preview.findChild(QComboBox, "PreviewOrientationCombo")
    assert orientation.currentText() == "Portrait"
    assert _saved() == {
        "print/orientation": "Portrait",
        "print/page_size": "Counter Slip",
        "print/page_size_name": "Counter Slip",
        "print/page_width_mm": 120.0,
        "print/page_height_mm": 190.0,
        "print/margins": "12,13,14,15",
    }


def test_printer_setup_saves_the_printer_but_not_its_own_minimum_margins(
    preview, manager, monkeypatch
):
    manager.printer.setPageMargins(QMarginsF(10, 10, 10, 10), MILLIMETER)
    monkeypatch.setattr(manager.printer, "printerName", lambda: "Counter Printer")
    offered = []

    class PrinterSetup(QPrintDialog):
        def exec(self):
            page_range = QAbstractPrintDialog.PrintDialogOption.PrintPageRange
            offered.append(self.testOption(page_range))
            self.printer().setPageMargins(QMarginsF(10, 20, 10, 20), MILLIMETER)
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(print_preview, "QPrintDialog", PrinterSetup)

    preview._choose_printer()

    assert _saved() == {"print/default_printer": "Counter Printer"}
    # Reports always print whole, so a range must not be offered.
    assert offered == [False]


def test_a_print_font_chosen_here_is_saved_and_shown(preview, manager, monkeypatch):
    chosen = QFont("Arial", 12)
    chosen.setBold(True)

    class FontDialog:
        def __init__(self, font, parent):
            assert font == manager.print_font
            assert parent is preview

        def exec(self):
            return QDialog.DialogCode.Accepted

        def get_selected_font(self):
            return chosen

    monkeypatch.setattr(print_preview, "CustomFontDialog", FontDialog)
    painted = []
    preview.preview_widget.paintRequested.connect(painted.append)

    preview._choose_print_font()

    assert len(painted) == 1
    for font in (manager.print_font, PrintManager().print_font):
        assert (font.family(), font.pointSizeF(), font.bold()) == ("Arial", 12, True)


# --- Printing and exporting ----------------------------------------------


def _answer_print(monkeypatch, *outcomes):
    answers = list(outcomes)
    monkeypatch.setattr(PrintManager, "quick_print", lambda *_args: answers.pop(0))


def test_a_print_closes_the_preview_without_a_message(manager, monkeypatch, messages):
    _answer_print(monkeypatch, PRINTED)

    def use(preview):
        _button(preview, "Print").trigger()
        assert not preview.isVisible()

    outcome = _show(monkeypatch, manager, _estimate(manager), use)

    assert outcome is PRINTED
    assert messages == []


def test_a_print_still_counts_when_the_view_choices_cannot_be_saved(
    manager, monkeypatch
):
    # A silver-bar list is issued on this outcome; the paper is already out.
    def fail(_preview):
        raise OSError("settings are locked")

    _answer_print(monkeypatch, PRINTED)
    monkeypatch.setattr(PrintPreviewDialog, "_save_view_choices", fail)

    outcome = _show(
        monkeypatch, manager, _bar_list(manager), PrintPreviewDialog.print_report
    )

    assert outcome == PRINTED


def test_a_failed_print_keeps_the_preview_open_and_says_why(
    manager, monkeypatch, messages
):
    _answer_print(monkeypatch, FAILED)

    def use(preview):
        _button(preview, "Print").trigger()
        assert preview.isVisible()

    outcome = _show(monkeypatch, manager, _estimate(manager), use)

    assert outcome is FAILED
    assert messages == [("critical", "Print Failed", "Out of paper.")]


def test_a_missing_printer_is_named_before_anything_is_painted(
    preview, manager, monkeypatch, messages
):
    monkeypatch.setattr(PrintManager, "quick_print", QUICK_PRINT)
    monkeypatch.setattr(
        print_manager, "quick_print_problem", lambda _: "'Counter' is missing."
    )
    monkeypatch.setattr(manager, "paint", lambda *_args: pytest.fail("painted"))

    preview.print_report()

    assert messages == [("critical", "Print Failed", "'Counter' is missing.")]


def test_a_print_cancelled_at_the_printer_shows_no_message(
    preview, monkeypatch, messages
):
    _answer_print(monkeypatch, PrintOutputOutcome(PrintOutputStatus.CANCELLED))

    preview.print_report()

    assert messages == []
    assert preview.outcome.cancelled


def test_export_saves_the_pdf_and_remembers_its_folder(
    manager, monkeypatch, messages, tmp_path
):
    suggested = []

    def choose(_parent, _title, name, _filter):
        suggested.append(name)
        return str(tmp_path / "slip.pdf"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)

    def export_twice(preview):
        _button(preview, "Export PDF").trigger()
        _button(preview, "Export PDF").trigger()
        assert preview.isVisible()

    outcome = _show(monkeypatch, manager, _estimate(manager), export_twice)

    # Saving a PDF is not a print: a bar list must not be issued for it.
    assert outcome.cancelled
    assert "ESTIMATE SLIP" in read_pdf(tmp_path / "slip.pdf")[0].text
    assert [message[:2] for message in messages] == [("information", "Saved")] * 2
    assert suggested[0] == "Estimate-EST-PARITY-001.pdf"
    assert suggested[1] == str(tmp_path / "Estimate-EST-PARITY-001.pdf")


def test_backing_out_of_export_does_nothing(preview, manager, monkeypatch, messages):
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: ("", ""))
    monkeypatch.setattr(manager, "paint", lambda *_args: pytest.fail("painted"))

    preview.export_pdf()

    assert messages == []
    assert _saved() == {}


def test_a_failed_print_followed_by_a_pdf_is_still_not_a_print(
    manager, monkeypatch, messages, tmp_path
):
    _answer_print(monkeypatch, FAILED)
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(tmp_path / "a.pdf"), "")
    )

    def use(preview):
        _button(preview, "Print").trigger()
        _button(preview, "Export PDF").trigger()
        _button(preview, "Close").trigger()

    outcome = _show(monkeypatch, manager, _bar_list(manager), use)

    assert not outcome.succeeded
    assert (tmp_path / "a.pdf").exists()
