from dataclasses import asdict
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QMarginsF, QSizeF, Qt, QTimer
from PySide6.QtGui import QAction, QFont, QKeySequence, QPageLayout, QPageSize
from PySide6.QtPrintSupport import (
    QAbstractPrintDialog,
    QPrintDialog,
    QPrinter,
    QPrintPreviewWidget,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QMenu,
    QMessageBox,
    QSpinBox,
    QToolBar,
    QToolButton,
    QWidget,
)

from silverestimate.infrastructure.settings import get_app_settings
from silverestimate.ui.estimate_print_document import EstimatePrintDocument
from silverestimate.ui.modern_print_primitives import (
    PrintLayoutError,
    paint_notice,
)
from silverestimate.ui.print_payload_builder import (
    PrintPayloadBuilder,
    PrintPreviewPayload,
)
from silverestimate.ui.print_preview_controller import PrintPreviewController
from silverestimate.ui.print_preview_dialog import PrintPreviewDialog
from silverestimate.ui.print_preview_output import PrintOutputOutcome, PrintOutputStatus
from silverestimate.ui.print_preview_session import PrintPreviewSession
from silverestimate.ui.silver_bar_print_document import (
    SilverBarListPrintDocument,
)


class _PreviewWidgetStub:
    def __init__(self):
        self.zoom_modes = []
        self.zoom_factor = None

    def setZoomMode(self, mode):
        self.zoom_modes.append(mode)

    def setZoomFactor(self, zoom_factor):
        self.zoom_factor = zoom_factor


def _estimate_document(*, show_tunch: bool = False) -> EstimatePrintDocument:
    return EstimatePrintDocument.from_mapping(
        {
            "header": {
                "voucher_no": "V-001",
                "date": "2026-07-26",
                "silver_rate": 100,
            },
            "items": [],
        },
        show_tunch=show_tunch,
    )


def _report_document() -> SilverBarListPrintDocument:
    return SilverBarListPrintDocument.from_rows(
        {"list_identifier": "LIST-001", "list_note": "Preview"},
        [],
    )


def _estimate_payload() -> PrintPreviewPayload:
    payload = PrintPayloadBuilder().build_estimate_preview_payload(
        "V-001",
        fetch_estimate=lambda _voucher: asdict(_estimate_document()),
    )
    assert payload is not None
    return payload


def _preview_session(
    preview: PrintPreviewDialog,
    payload: PrintPreviewPayload,
) -> PrintPreviewSession:
    return PrintPreviewSession(
        preview=preview,
        payload=payload,
        render_document=lambda *_args: None,
    )


def test_custom_preview_dialog_owns_single_toolbar_and_preview_canvas(qtbot):
    preview = PrintPreviewDialog(QPrinter())
    qtbot.addWidget(preview)

    assert preview.objectName() == "PrintPreviewDialog"
    assert preview.isModal()
    assert preview.findChild(QToolBar) is preview.toolbar
    assert len(preview.findChildren(QToolBar)) == 1
    assert preview.findChild(QPrintPreviewWidget) is preview.preview_widget
    assert preview.preview_widget.objectName() == "PrintPreviewCanvas"
    assert preview.layout().count() == 2


def test_preview_toolbar_uses_single_custom_icon_set(qtbot):
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: None,
        get_print_font=lambda: QFont("Arial", 8),
        persist_print_font=lambda _font: None,
    )
    payload = _estimate_payload()
    preview = PrintPreviewDialog(controller._printer)
    qtbot.addWidget(preview)

    controller._toolbar_builder.build(_preview_session(preview, payload), None)

    toolbar = preview.findChild(QToolBar)
    assert toolbar is not None
    assert toolbar.objectName() == "PrintPreviewToolbar"
    assert not toolbar.isMovable()
    assert not toolbar.isFloatable()
    assert toolbar.iconSize().width() == 16
    assert preview.findChild(QWidget, "PreviewPageNavigator") is not None
    format_combo = preview.findChild(QComboBox, "PreviewFormatCombo")
    assert format_combo is None
    tunch_checkbox = preview.findChild(QCheckBox, "PreviewTunchCheckbox")
    assert tunch_checkbox is not None
    assert tunch_checkbox.isChecked() is False

    print_action = next(
        action for action in toolbar.actions() if action.text() == "Print"
    )
    assert (
        print_action.shortcut().matches(QKeySequence("Ctrl+P"))
        == QKeySequence.SequenceMatch.ExactMatch
    )
    assert print_action.shortcutContext() == Qt.ShortcutContext.WindowShortcut

    action_texts = [action.text() for action in toolbar.actions() if action.text()]

    assert "Quick Print" not in action_texts
    assert "Save PDF" not in action_texts
    assert "Printer" not in action_texts
    assert "Page setup" not in action_texts
    assert "Fit width" not in action_texts
    assert "Fit page" not in action_texts
    assert "Zoom out" not in action_texts
    assert "Zoom in" not in action_texts
    assert "First page" not in action_texts
    assert "Previous page" not in action_texts
    assert "Next page" not in action_texts
    assert "Last page" not in action_texts
    assert "Show single page" not in action_texts
    assert "Show facing pages" not in action_texts
    assert "Show overview of all pages" not in action_texts

    # Setup actions are named in the More menu, not icon-only buttons here.
    expected_toolbar_actions = [
        "Print",
        "Export PDF",
        "Fit Width",
        "Fit Page",
        "Zoom Out",
        "Zoom In",
        "Close",
    ]
    assert action_texts == expected_toolbar_actions

    for action_text in expected_toolbar_actions:
        action = next(
            action for action in toolbar.actions() if action.text() == action_text
        )
        button = toolbar.widgetForAction(action)
        assert isinstance(button, QToolButton)
        assert button.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        assert button.accessibleName() == action_text

    more_button = toolbar.findChild(QToolButton, "PreviewMoreButton")
    zoom = toolbar.findChild(QSpinBox, "PreviewZoomSpin")
    assert zoom is not None
    zoom.setValue(150)
    assert preview.preview_widget.zoomFactor() == 1.5
    preview.preview_widget.setZoomFactor(1.25)
    qtbot.waitUntil(lambda: zoom.value() == 125)
    assert more_button is not None
    assert more_button.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonTextBesideIcon
    assert more_button.accessibleName() == "More preview actions"
    more_action = next(
        action
        for action in toolbar.actions()
        if toolbar.widgetForAction(action) is more_button
    )
    page_navigator = preview.findChild(QWidget, "PreviewPageNavigator")
    page_action = next(
        action
        for action in toolbar.actions()
        if toolbar.widgetForAction(action) is page_navigator
    )
    fit_width_action = next(
        action for action in toolbar.actions() if action.text() == "Fit Width"
    )
    fit_page_action = next(
        action for action in toolbar.actions() if action.text() == "Fit Page"
    )
    print_action = next(
        action for action in toolbar.actions() if action.text() == "Print"
    )
    export_action = next(
        action for action in toolbar.actions() if action.text() == "Export PDF"
    )
    orientation_combo = preview.findChild(QComboBox, "PreviewOrientationCombo")
    orientation_action = next(
        action
        for action in toolbar.actions()
        if toolbar.widgetForAction(action) is orientation_combo
    )
    tunch_action = next(
        action
        for action in toolbar.actions()
        if toolbar.widgetForAction(action) is tunch_checkbox
    )
    ordered_actions = toolbar.actions()
    assert ordered_actions.index(print_action) < ordered_actions.index(export_action)
    assert ordered_actions.index(export_action) < ordered_actions.index(
        orientation_action
    )
    assert ordered_actions.index(orientation_action) < ordered_actions.index(
        tunch_action
    )
    assert ordered_actions.index(tunch_action) < ordered_actions.index(fit_width_action)
    assert toolbar.actions().index(more_action) > toolbar.actions().index(
        fit_width_action
    )
    assert toolbar.actions().index(fit_page_action) < toolbar.actions().index(
        page_action
    )
    assert toolbar.actions().index(page_action) < toolbar.actions().index(more_action)
    assert toolbar.actions()[-1].text() == "Close"
    assert fit_width_action.priority() == QAction.Priority.NormalPriority
    assert fit_page_action.priority() == QAction.Priority.NormalPriority
    more_menu = more_button.menu()
    assert isinstance(more_menu, QMenu)
    menu_action_texts = [
        action.text() for action in more_menu.actions() if action.text()
    ]
    expected_menu_actions = [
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
    assert menu_action_texts == expected_menu_actions

    for action in [*toolbar.actions(), *more_menu.actions()]:
        if action.text() in set(expected_toolbar_actions + expected_menu_actions):
            assert not action.icon().isNull()


def test_silver_bar_preview_exposes_print_font_without_format_controls(qtbot):
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: None,
        get_print_font=lambda: QFont("Arial", 8),
        persist_print_font=lambda _font: None,
    )
    payload = PrintPreviewPayload(
        document=_report_document(),
        title="Print Preview - List LIST-001",
        document_kind="silver_bar_list",
        identifier="LIST-001",
        suggested_filename="Silver-Bar-List-LIST-001.pdf",
    )
    preview = PrintPreviewDialog(controller._printer)
    qtbot.addWidget(preview)

    controller._toolbar_builder.build(_preview_session(preview, payload), None)

    toolbar = preview.findChild(QToolBar)
    assert toolbar is not None
    more_menu = toolbar.findChild(QToolButton, "PreviewMoreButton").menu()
    action_texts = [action.text() for action in more_menu.actions()]
    assert "Print Font" in action_texts
    assert preview.findChild(QComboBox, "PreviewFormatCombo") is None
    assert preview.findChild(QCheckBox, "PreviewTunchCheckbox") is None


def test_ctrl_p_prints_active_preview_instead_of_main_window(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    main_print_calls = []
    main_print_action = QAction("Main Print", parent)
    main_print_action.setShortcut("Ctrl+P")
    main_print_action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
    main_print_action.triggered.connect(lambda: main_print_calls.append(True))
    parent.addAction(main_print_action)

    preview_print_calls = []
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: None,
    )
    controller._output_controller.quick_print_current = lambda *args: (
        preview_print_calls.append(args)
    )
    preview = PrintPreviewDialog(controller._printer, parent)
    qtbot.addWidget(preview)
    preview_widget = preview.findChild(QPrintPreviewWidget)
    controller._toolbar_builder.build(
        _preview_session(preview, _estimate_payload()),
        parent,
    )

    parent.show()
    preview.show()
    preview.raise_()
    preview.activateWindow()
    preview_widget.setFocus()
    qtbot.waitUntil(preview.isActiveWindow)
    QTest.keyClick(
        preview_widget,
        Qt.Key.Key_P,
        Qt.KeyboardModifier.ControlModifier,
    )
    qtbot.waitUntil(lambda: len(preview_print_calls) == 1)

    assert len(preview_print_calls) == 1
    assert main_print_calls == []


def test_page_keys_trigger_preview_navigation_with_document_focus(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: None,
    )
    preview = PrintPreviewDialog(controller._printer, parent)
    qtbot.addWidget(preview)
    preview_widget = preview.findChild(QPrintPreviewWidget)
    controller._toolbar_builder.build(
        _preview_session(preview, _estimate_payload()),
        parent,
    )
    page_actions = {
        action.shortcut().toString(): action
        for action in preview.actions()
        if not action.shortcut().isEmpty()
    }
    assert {"PgUp", "PgDown"} <= page_actions.keys()
    assert all(
        page_actions[key].shortcutContext() == Qt.ShortcutContext.WindowShortcut
        for key in ("PgUp", "PgDown")
    )
    triggered = []
    page_actions["PgUp"].triggered.connect(lambda: triggered.append("up"))
    page_actions["PgDown"].triggered.connect(lambda: triggered.append("down"))

    parent.show()
    preview.show()
    preview.raise_()
    preview.activateWindow()
    preview_widget.setFocus()
    qtbot.waitUntil(preview.isActiveWindow)

    QTest.keyClick(preview_widget, Qt.Key.Key_PageDown)
    QTest.keyClick(preview_widget, Qt.Key.Key_PageUp)
    qtbot.waitUntil(lambda: len(triggered) == 2)

    assert triggered == ["down", "up"]


def test_preview_print_font_dialog_persists_selection_and_refreshes(
    monkeypatch,
) -> None:
    initial_font = QFont("Arial", 8)
    selected_font = QFont("Arial", 12)
    selected_font.setPointSizeF(12.0)
    selected_font.setBold(True)
    persisted_fonts = []

    class _PreviewWidget:
        def __init__(self) -> None:
            self.update_calls = 0

        def updatePreview(self) -> None:
            self.update_calls += 1

    class _Preview:
        def __init__(self) -> None:
            self.preview_widget = _PreviewWidget()
            self.repaint_calls = 0

        def repaint(self) -> None:
            self.repaint_calls += 1

    class _FontDialog:
        def __init__(self, font, parent) -> None:
            assert font.family() == initial_font.family()
            assert parent is preview

        def exec(self):
            return QDialog.DialogCode.Accepted

        def get_selected_font(self):
            return selected_font

    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: None,
        get_print_font=lambda: initial_font,
        persist_print_font=persisted_fonts.append,
    )
    preview = _Preview()
    monkeypatch.setattr(
        "silverestimate.ui.print_preview_toolbar.CustomFontDialog",
        _FontDialog,
    )

    controller._toolbar_builder.choose_print_font(preview)

    assert persisted_fonts == [selected_font]
    assert preview.preview_widget.update_calls == 1
    assert preview.repaint_calls == 0


@pytest.mark.parametrize(
    "saved_zoom, zoom_mode",
    [
        pytest.param(None, QPrintPreviewWidget.ZoomMode.FitToWidth, id="fit-width"),
        pytest.param(1.75, QPrintPreviewWidget.ZoomMode.CustomZoom, id="saved-zoom"),
    ],
)
def test_preview_opens_at_the_saved_zoom_or_fits_the_width(
    qt_app, settings_stub, saved_zoom, zoom_mode
):
    del qt_app, settings_stub
    if saved_zoom is not None:
        get_app_settings().setValue("print/preview_zoom", saved_zoom)
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: None,
    )
    preview_widget = _PreviewWidgetStub()

    controller._preferences.apply_initial_zoom(preview_widget)

    assert preview_widget.zoom_modes == [zoom_mode]
    assert preview_widget.zoom_factor == saved_zoom


def test_focus_preview_activates_dialog_and_document_view():
    class _FocusStub:
        def __init__(self):
            self.focus_reasons = []

        def setFocus(self, reason):
            self.focus_reasons.append(reason)

    class _PreviewStub(_FocusStub):
        def __init__(self):
            super().__init__()
            self.raise_calls = 0
            self.activate_calls = 0

        def raise_(self):
            self.raise_calls += 1

        def activateWindow(self):
            self.activate_calls += 1

    preview = _PreviewStub()
    preview_widget = _FocusStub()

    PrintPreviewSession.focus(preview, preview_widget)

    assert preview.raise_calls == 1
    assert preview.activate_calls == 1
    assert preview_widget.focus_reasons == [Qt.FocusReason.ActiveWindowFocusReason]


def _print_settings() -> dict[str, object]:
    settings = get_app_settings()
    return {
        key: settings.value(key)
        for key in settings.allKeys()
        if key.startswith("print/")
    }


def _open_and_close(monkeypatch, controller, payload, use=lambda preview: None):
    """Open a real preview, let ``use`` act in it, then close it."""

    def run(preview):
        use(preview)
        preview.reject()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(PrintPreviewDialog, "exec", run)
    return controller.open_preview(payload)


@pytest.mark.parametrize("saved_zoom", [None, 1.25])
def test_closing_a_preview_saves_nothing_that_was_not_changed(
    qt_app, monkeypatch, settings_stub, saved_zoom
):
    del qt_app, settings_stub
    settings = get_app_settings()
    settings.setValue("print/default_printer", "Missing Printer")
    settings.setValue("print/margins", "10,2,10,2")
    if saved_zoom is not None:
        settings.setValue("print/preview_zoom", saved_zoom)
    before = _print_settings()
    # A printer that raises small margins to its own minimum.
    printer = QPrinter()
    printer.setPageMargins(QMarginsF(10, 6, 10, 6), QPageLayout.Unit.Millimeter)
    controller = PrintPreviewController(
        printer=printer, render_document=lambda *args: None
    )

    _open_and_close(monkeypatch, controller, _estimate_payload())

    assert _print_settings() == before


def test_choices_made_in_a_preview_are_remembered(qt_app, monkeypatch, settings_stub):
    del qt_app, settings_stub
    shown_tunch = []
    printer = QPrinter()
    printer.setPageOrientation(QPageLayout.Orientation.Landscape)
    controller = PrintPreviewController(
        printer=printer,
        render_document=lambda *args: None,
        persist_tunch_visibility=shown_tunch.append,
    )

    def use(preview):
        preview.findChild(QCheckBox, "PreviewTunchCheckbox").setChecked(True)
        preview.findChild(QSpinBox, "PreviewZoomSpin").setValue(150)
        preview.findChild(QComboBox, "PreviewOrientationCombo").setCurrentText(
            "Portrait"
        )

    _open_and_close(monkeypatch, controller, _estimate_payload(), use)

    assert _print_settings() == {
        "print/show_tunch": True,
        "print/preview_zoom": 1.5,
        "print/orientation": "Portrait",
    }
    assert shown_tunch == [True]


def test_choosing_fit_width_replaces_a_saved_zoom(qt_app, monkeypatch, settings_stub):
    del qt_app, settings_stub
    get_app_settings().setValue("print/preview_zoom", 1.75)
    controller = PrintPreviewController(
        printer=QPrinter(), render_document=lambda *args: None
    )

    _open_and_close(
        monkeypatch,
        controller,
        _estimate_payload(),
        lambda preview: preview.preview_widget.fitToWidth(),
    )

    assert controller._preferences.load_zoom().use_fit_width


def test_page_setup_saves_its_changes_and_updates_the_orientation_box(
    qtbot, monkeypatch, settings_stub
):
    del settings_stub
    printer = QPrinter()
    printer.setPageOrientation(QPageLayout.Orientation.Landscape)
    printer.setPageMargins(QMarginsF(10, 10, 10, 10), QPageLayout.Unit.Millimeter)
    controller = PrintPreviewController(
        printer=printer, render_document=lambda *args: None
    )
    preview = PrintPreviewDialog(printer)
    qtbot.addWidget(preview)
    controller._toolbar_builder.build(
        _preview_session(preview, _estimate_payload()), None
    )
    orientation = preview.findChild(QComboBox, "PreviewOrientationCombo")
    assert orientation.currentText() == "Landscape"

    class _PageSetup:
        def __init__(self, target, _parent):
            self.target = target

        def exec(self):
            self.target.setPageSize(
                QPageSize(
                    QSizeF(120.0, 190.0), QPageSize.Unit.Millimeter, "Counter Slip"
                )
            )
            self.target.setPageOrientation(QPageLayout.Orientation.Portrait)
            self.target.setPageMargins(
                QMarginsF(12, 13, 14, 15), QPageLayout.Unit.Millimeter
            )
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(
        "silverestimate.ui.print_preview_page_setup.QPageSetupDialog", _PageSetup
    )

    assert controller._page_setup.open_page_setup(preview)

    assert orientation.currentText() == "Portrait"
    assert _print_settings() == {
        "print/orientation": "Portrait",
        "print/page_size": "Counter Slip",
        "print/page_size_name": "Counter Slip",
        "print/page_width_mm": 120.0,
        "print/page_height_mm": 190.0,
        "print/margins": "12,13,14,15",
    }


def test_printer_setup_saves_the_printer_but_not_its_own_minimum_margins(
    qtbot, monkeypatch, settings_stub
):
    del settings_stub
    printer = QPrinter()
    printer.setPageMargins(QMarginsF(10, 10, 10, 10), QPageLayout.Unit.Millimeter)
    monkeypatch.setattr(printer, "printerName", lambda: "Counter Printer")
    controller = PrintPreviewController(
        printer=printer, render_document=lambda *args: None
    )
    preview = PrintPreviewDialog(printer)
    qtbot.addWidget(preview)
    offered = {}

    class _PrintDialog(QPrintDialog):
        def exec(self):
            offered["page range"] = self.testOption(
                QAbstractPrintDialog.PrintDialogOption.PrintPageRange
            )
            self.printer().setPageMargins(
                QMarginsF(10, 20, 10, 20), QPageLayout.Unit.Millimeter
            )
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(
        "silverestimate.ui.print_preview_page_setup.QPrintDialog", _PrintDialog
    )

    assert controller._page_setup.choose_printer(preview)

    assert _print_settings() == {"print/default_printer": "Counter Printer"}
    # Reports always print whole, so a range must not be offered.
    assert offered == {"page range": False}


def test_a_closed_preview_is_deleted_with_its_timer(
    qtbot, qt_app, monkeypatch, settings_stub
):
    del settings_stub
    screen = QWidget()
    qtbot.addWidget(screen)
    controller = PrintPreviewController(
        printer=QPrinter(), render_document=lambda *args: None
    )

    def run(preview):
        zoom = preview.findChild(QSpinBox, "PreviewZoomSpin")
        poll = next(t for t in zoom.findChildren(QTimer) if t.interval() == 150)
        assert poll.isActive()
        preview.reject()
        assert not poll.isActive()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(PrintPreviewDialog, "exec", run)
    for _ in range(3):
        controller.open_preview(_estimate_payload(), parent_widget=screen)
    qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    assert screen.findChildren(PrintPreviewDialog) == []
    assert controller._navigation._wheel_zoom_filters == {}


def test_a_preview_that_does_not_fit_shows_the_reason_on_the_page(qtbot, monkeypatch):
    def refuse(_printer, _document):
        raise PrintLayoutError("The printable page is too small for report rows.")

    drawn = []
    monkeypatch.setattr(
        "silverestimate.ui.print_preview_session.paint_notice",
        lambda printer, text: (drawn.append(text), paint_notice(printer, text)),
    )
    printer = QPrinter()
    preview = PrintPreviewDialog(printer)
    qtbot.addWidget(preview)
    session = PrintPreviewSession(
        preview=preview, payload=_estimate_payload(), render_document=refuse
    )
    session.bind_renderer()

    session.refresh()

    assert preview.preview_widget.pageCount() == 1
    assert "too small for report rows" in drawn[0]
    assert "smaller print font" in drawn[0]


def test_preview_tunch_toggle_refreshes(qtbot) -> None:
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: None,
    )
    preview = PrintPreviewDialog(controller._printer)
    qtbot.addWidget(preview)
    session = _preview_session(preview, _estimate_payload())

    session.switch_tunch_visibility(True)

    assert session.payload.show_tunch is True


def test_preview_opens_the_bottom_margin_only_while_the_page_is_drawn(qtbot):
    # Qt greys out what lies in the margins, and bar lists print into the bottom.
    printer = QPrinter()
    printer.setPageMargins(QMarginsF(10, 11, 12, 30), QPageLayout.Unit.Millimeter)
    preview = PrintPreviewDialog(printer)
    qtbot.addWidget(preview)
    session = PrintPreviewSession(
        preview=preview,
        payload=_estimate_payload(),
        render_document=lambda *_args: None,
    )
    session.bind_renderer()
    while_drawn = []
    preview.preview_widget.paintRequested.connect(
        lambda target: while_drawn.append(target.pageLayout())
    )

    session.refresh()

    unit = QPageLayout.Unit.Millimeter
    assert while_drawn[0].margins(unit).bottom() < 30
    margins = printer.pageLayout().margins(unit)
    assert [round(margins.left()), round(margins.top())] == [10, 11]
    assert [round(margins.right()), round(margins.bottom())] == [12, 30]


@pytest.fixture
def quick_print_preview(qt_app):
    class Preview:
        def __init__(self):
            self.accept_calls = 0

        def accept(self):
            self.accept_calls += 1

    return Preview(), _estimate_payload()


def test_quick_print_closes_preview_without_success_popup(
    monkeypatch, quick_print_preview
):
    render_calls = []
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: render_calls.append(args),
    )
    preview, payload = quick_print_preview

    def _unexpected_information(*args, **kwargs):
        raise AssertionError("Success popup should not be shown after quick print")

    monkeypatch.setattr(QMessageBox, "information", _unexpected_information)
    monkeypatch.setattr(
        "silverestimate.ui.print_preview_output.validate_quick_print_printer",
        lambda printer: (True, ""),
    )

    outcome = controller._output_controller.quick_print_current(
        preview,
        payload,
        parent_widget=None,
    )

    assert outcome.status is PrintOutputStatus.SUCCESS
    assert len(render_calls) == 1
    assert preview.accept_calls == 1


def test_quick_print_failure_keeps_preview_open_and_shows_error(
    monkeypatch, quick_print_preview
):
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    preview, payload = quick_print_preview
    critical_calls = []
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda *args: critical_calls.append(args),
    )
    monkeypatch.setattr(
        "silverestimate.ui.print_preview_output.validate_quick_print_printer",
        lambda printer: (True, ""),
    )

    outcome = controller._output_controller.quick_print_current(
        preview,
        payload,
        parent_widget=None,
    )

    assert outcome.status is PrintOutputStatus.FAILED
    assert preview.accept_calls == 0
    assert len(critical_calls) == 1


def test_quick_print_blocks_missing_printer_before_render(
    monkeypatch, quick_print_preview
):
    render_calls = []
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: render_calls.append(args),
    )
    preview, payload = quick_print_preview
    critical_calls = []
    monkeypatch.setattr(
        "silverestimate.ui.print_preview_output.validate_quick_print_printer",
        lambda printer: (False, "The selected printer is no longer available."),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda *args: critical_calls.append(args),
    )

    outcome = controller._output_controller.quick_print_current(
        preview,
        payload,
        parent_widget=None,
    )

    assert outcome.status is PrintOutputStatus.VALIDATION_FAILED
    assert render_calls == []
    assert preview.accept_calls == 0
    assert len(critical_calls) == 1
    assert "no longer available" in critical_calls[0][2]


def test_export_pdf_writes_temp_then_replaces_target(
    qt_app, settings_stub, tmp_path, monkeypatch
):
    del qt_app, settings_stub
    target = tmp_path / "estimate.pdf"
    target.write_bytes(b"old-pdf")
    render_targets = []

    def _render_pdf(printer, document):
        del document
        output_path = Path(printer.outputFileName())
        render_targets.append(output_path)
        output_path.write_bytes(b"%PDF-1.4\nok\n")

    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=_render_pdf,
    )
    payload = PrintPreviewPayload(
        document=_estimate_document(),
        title="Print Preview",
        document_kind="estimate",
        identifier="V-006",
        suggested_filename="Estimate-V-006.pdf",
    )
    info_calls = []
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(target), "PDF Files (*.pdf)"),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *args: info_calls.append(args),
    )

    outcome = controller._output_controller.export_pdf_via_dialog(
        payload,
        parent_widget=None,
    )

    assert outcome.status is PrintOutputStatus.SUCCESS
    assert target.read_bytes() == b"%PDF-1.4\nok\n"
    assert render_targets
    assert render_targets[0] != target
    assert not list(tmp_path.glob(".silverestimate-*.pdf"))
    assert len(info_calls) == 1


def test_export_pdf_empty_temp_keeps_existing_file(
    qt_app, settings_stub, tmp_path, monkeypatch
):
    del qt_app, settings_stub
    target = tmp_path / "estimate.pdf"
    target.write_bytes(b"old-pdf")

    def _render_empty_pdf(printer, document):
        del document
        Path(printer.outputFileName()).write_bytes(b"")

    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=_render_empty_pdf,
    )
    payload = PrintPreviewPayload(
        document=_estimate_document(),
        title="Print Preview",
        document_kind="estimate",
        identifier="V-007",
        suggested_filename="Estimate-V-007.pdf",
    )
    critical_calls = []
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(target), "PDF Files (*.pdf)"),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda *args: critical_calls.append(args),
    )

    outcome = controller._output_controller.export_pdf_via_dialog(
        payload,
        parent_widget=None,
    )

    assert outcome.status is PrintOutputStatus.FAILED
    assert target.read_bytes() == b"old-pdf"
    assert not list(tmp_path.glob(".silverestimate-*.pdf"))
    assert len(critical_calls) == 1


@pytest.mark.parametrize(
    "operation,expected",
    [
        ("Print", PrintOutputStatus.SUCCESS),
        ("Export PDF", PrintOutputStatus.CANCELLED),
        ("Close", PrintOutputStatus.CANCELLED),
    ],
)
def test_preview_returns_only_physical_print_outcome(
    qtbot, monkeypatch, operation, expected
):
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: None,
        get_print_font=lambda: QFont("Arial", 8),
        persist_print_font=lambda _font: None,
    )
    monkeypatch.setattr(
        controller._output_controller._service,
        "quick_print",
        lambda payload: PrintOutputOutcome(PrintOutputStatus.SUCCESS),
    )
    monkeypatch.setattr(
        controller._output_controller,
        "export_pdf_via_dialog",
        lambda *a: PrintOutputOutcome(
            PrintOutputStatus.SUCCESS, output_path="example.pdf"
        ),
    )

    def execute(preview):
        qtbot.addWidget(preview)
        next(
            action for action in preview.toolbar.actions() if action.text() == operation
        ).trigger()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(PrintPreviewDialog, "exec", execute)
    outcome = controller.open_preview(_estimate_payload())
    assert outcome.status is expected


def test_narrow_preview_drops_captions_instead_of_hiding_buttons(qtbot):
    controller = PrintPreviewController(
        printer=QPrinter(),
        render_document=lambda *args: None,
        get_print_font=lambda: QFont("Arial", 8),
        persist_print_font=lambda _font: None,
    )
    preview = PrintPreviewDialog(controller._printer)
    qtbot.addWidget(preview)
    controller._toolbar_builder.build(
        _preview_session(preview, _estimate_payload()), None
    )
    toolbar = preview.toolbar
    compactor = preview.toolbar_compactor
    full_width = toolbar.sizeHint().width()

    def styles():
        return {
            action.text(): toolbar.widgetForAction(action).toolButtonStyle()
            for action in toolbar.actions()
            if action.text()
        }

    assert compactor.compact_width < full_width
    assert not compactor.compact

    compactor.sync(full_width - 1)
    assert compactor.compact
    compact = styles()
    for text in ("Export PDF", "Fit Width", "Fit Page", "Close"):
        assert compact[text] == Qt.ToolButtonStyle.ToolButtonIconOnly
    # The two that matter most keep their words.
    assert compact["Print"] == Qt.ToolButtonStyle.ToolButtonTextBesideIcon
    assert toolbar.minimumWidth() <= compactor.compact_width

    compactor.sync(full_width + 1)
    assert not compactor.compact
    assert styles()["Export PDF"] == Qt.ToolButtonStyle.ToolButtonTextBesideIcon

    orientation = preview.findChild(QComboBox, "PreviewOrientationCombo")
    # Sized to its longest entry: a fixed width used to cut "Landscape".
    assert orientation.sizeAdjustPolicy() == QComboBox.SizeAdjustPolicy.AdjustToContents
