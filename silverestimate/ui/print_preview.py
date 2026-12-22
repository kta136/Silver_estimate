"""The print preview window."""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QColor, QResizeEvent, QWheelEvent
from PySide6.QtPrintSupport import (
    QAbstractPrintDialog,
    QPageSetupDialog,
    QPrintDialog,
    QPrinter,
    QPrintPreviewWidget,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from silverestimate.infrastructure.settings import SettingsKey, get_app_settings

from .custom_font_dialog import CustomFontDialog
from .icons import get_icon
from .print_page_settings import (
    ORIENTATIONS,
    load_preview_zoom,
    printer_page_settings,
    save_print_page_changes,
)
from .print_painter import PrintLayoutError, open_bottom_margin, paint_notice
from .theme_tokens import (
    CARD_BORDER,
    CARD_BORDER_SOFT,
    FIELD_TEXT,
    HEADER_BG,
    INPUT_BORDER,
    PAGE_BG,
    SELECTION_BG,
    SURFACE_BG,
    TEXT_STRONG,
)
from .themed_controls import ThemedComboBox, ThemedSpinBox
from .toolbar_overflow import ToolbarOverflow
from .window_sizing import resize_to_available_screen, set_usable_minimum_size

if TYPE_CHECKING:
    from .print_manager import PrintManager, PrintOutputOutcome, PrintPayload

LOGGER = logging.getLogger(__name__)

ZoomMode = QPrintPreviewWidget.ZoomMode
ViewMode = QPrintPreviewWidget.ViewMode

STYLE = f"""
    QDialog#PrintPreviewDialog {{
        background-color: {PAGE_BG};
    }}
    QPrintPreviewWidget#PrintPreviewCanvas {{
        background-color: #e5e7eb;
        border-top: 1px solid {CARD_BORDER};
    }}
    """

TOOLBAR_STYLE = f"""
    QToolBar#PrintPreviewToolbar {{
        background-color: {HEADER_BG};
        border: 1px solid {CARD_BORDER};
        spacing: 4px;
        padding: 4px;
    }}
    QToolBar#PrintPreviewToolbar QToolButton {{
        background-color: {SURFACE_BG};
        border: 1px solid {INPUT_BORDER};
        border-radius: 6px;
        color: {TEXT_STRONG};
        min-height: 30px;
        padding: 4px 6px;
    }}
    QToolBar#PrintPreviewToolbar QToolButton:hover {{
        background-color: {SELECTION_BG};
        border-color: {FIELD_TEXT};
    }}
    QToolBar#PrintPreviewToolbar QToolButton:checked {{
        background-color: {SELECTION_BG};
        border-color: {FIELD_TEXT};
    }}
    QToolBar#PrintPreviewToolbar QToolButton:disabled {{
        background-color: {CARD_BORDER_SOFT};
        border-color: {CARD_BORDER};
        color: {FIELD_TEXT};
    }}
    QToolBar#PrintPreviewToolbar::separator {{
        background-color: {CARD_BORDER_SOFT};
        height: 1px;
        width: 1px;
        margin: 6px;
    }}
    QWidget#PreviewPageNavigator {{
        background-color: {SURFACE_BG};
        border: 1px solid {INPUT_BORDER};
        border-radius: 6px;
    }}
    QWidget#PreviewPageNavigator QLabel {{
        color: {FIELD_TEXT};
    }}
    QComboBox#PreviewOrientationCombo {{
        min-height: 28px;
    }}
    QSpinBox#PreviewPageSpin {{
        min-width: 52px;
        max-width: 60px;
        min-height: 28px;
    }}
    """


class PrintPreviewDialog(QDialog):
    """Show a report as it will print; print it, export it and set up the page."""

    def __init__(
        self, manager: PrintManager, payload: PrintPayload, parent: QWidget | None
    ) -> None:
        super().__init__(parent)
        self._manager = manager
        self._payload = payload
        # The outcome of the last print from here; None if there was none.
        self.outcome: PrintOutputOutcome | None = None
        self._restore_margin: Callable[[], None] | None = None
        self._opened_with_tunch = manager.show_tunch

        self.setObjectName("PrintPreviewDialog")
        self.setWindowTitle(payload.title)
        self.setModal(True)
        self.setSizeGripEnabled(True)
        self.setMinimumSize(760, 420)
        self.setStyleSheet(STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.preview_widget = QPrintPreviewWidget(manager.printer, self)
        self.preview_widget.setObjectName("PrintPreviewCanvas")
        canvas = self.preview_widget.findChild(QGraphicsView)
        assert canvas is not None
        canvas.setBackgroundBrush(QColor("#e5e7eb"))
        canvas.viewport().installEventFilter(self)
        self.preview_widget.paintRequested.connect(self._paint)
        self.preview_widget.previewChanged.connect(self._preview_changed)
        # None while the page follows the width of the window.
        self._opened_zoom: float | None = None
        settings = get_app_settings()
        if settings.contains(SettingsKey.PRINT_PREVIEW_ZOOM):
            self._opened_zoom = load_preview_zoom(settings)
            self.preview_widget.setZoomMode(ZoomMode.CustomZoom)
            self.preview_widget.setZoomFactor(self._opened_zoom)
        else:
            self.preview_widget.setZoomMode(ZoomMode.FitToWidth)

        self.toolbar = QToolBar(self)
        # In place before it is filled: its style decides the size of the boxes.
        layout.addWidget(ToolbarOverflow(self.toolbar))
        layout.addWidget(self.preview_widget, 1)
        self._build_toolbar()

        self._full_width = self.toolbar.sizeHint().width()
        # The window may not be made narrower than the toolbar without captions,
        # unless the screen itself is.
        self._show_captions(False)
        set_usable_minimum_size(
            self,
            width=max(self.minimumWidth(), self.toolbar.sizeHint().width()),
            height=self.minimumHeight(),
        )
        self._show_captions(True)

    def run(self) -> PrintOutputOutcome | None:
        """Show the window until it is closed; return the outcome of printing."""
        resize_to_available_screen(
            self, preferred_width=1280, preferred_height=820, margin=24
        )
        self.showMaximized()
        QTimer.singleShot(0, self, self._refresh_and_focus)
        try:
            self.exec()
        finally:
            # Its parent is a long-lived screen, which would keep every preview.
            self.deleteLater()
        try:
            self._save_view_choices()
        except Exception:
            # The report may be on paper already; that must not count as failed.
            LOGGER.warning("Could not save the preview choices", exc_info=True)
        return self.outcome

    # --- Toolbar ---------------------------------------------------------

    def _build_toolbar(self) -> None:
        toolbar = self.toolbar
        toolbar.setObjectName("PrintPreviewToolbar")
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        toolbar.setContentsMargins(4, 4, 4, 4)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toolbar.setIconSize(QSize(16, 16))
        toolbar.setStyleSheet(TOOLBAR_STYLE)

        # A white icon: the default dark one disappears on the teal button.
        print_button = self._add_button(
            "print",
            "Print",
            "Send directly to the selected printer (Ctrl+P)",
            self.print_report,
            "Ctrl+P",
            icon_color="#ffffff",
        )
        print_button.setStyleSheet(
            "background: #007f89; color: white; border-color: #007f89;"
        )
        export = self._add_button(
            "save_pdf",
            "Export PDF",
            "Export the current preview to a PDF file (Ctrl+S)",
            self.export_pdf,
            "Ctrl+S",
        )
        toolbar.addWidget(self._orientation_combo())
        if self._payload.with_tunch is not None:
            tunch = QCheckBox("Show Tunch", self)
            tunch.setObjectName("PreviewTunchCheckbox")
            tunch.setChecked(self._manager.show_tunch)
            tunch.setToolTip("Show or hide the optional Tunch column in this estimate")
            tunch.toggled.connect(self._show_tunch)
            toolbar.addWidget(tunch)
        toolbar.addSeparator()
        view = self.preview_widget
        fit_width = self._add_button(
            "fit_width", "Fit Width", "Fit width (Ctrl+W)", view.fitToWidth, "Ctrl+W"
        )
        fit_page = self._add_button(
            "fit_page", "Fit Page", "Fit page (Ctrl+F)", view.fitInView, "Ctrl+F"
        )
        zoom_out = self._add_button(
            "zoom_out", "Zoom Out", "Zoom out (Ctrl+-)", self._zoom_out, "Ctrl+-"
        )
        zoom_in = self._add_button(
            "zoom_in", "Zoom In", "Zoom in (Ctrl++)", self._zoom_in, "Ctrl++"
        )
        for button in (zoom_out, zoom_in):
            button.defaultAction().setPriority(QAction.Priority.LowPriority)
        toolbar.addWidget(self._zoom_box())
        spacer = QWidget(self)
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)
        toolbar.addWidget(self._page_box())
        close = self._action("close", "Close", "Close print preview", self.close)
        toolbar.addWidget(self._more_button(close))
        toolbar.addAction(close)
        # Their icons say enough once the window is too narrow for every
        # caption. Print and More always keep theirs.
        self._compactable = (export, fit_width, fit_page, self._button_of(close))

    def _more_button(self, close: QAction) -> QToolButton:
        """Printer, page and font setup are chosen rarely, so they sit in a menu."""
        menu = QMenu("More preview actions", self)
        menu.setObjectName("PreviewMoreMenu")
        menu.addAction(
            self._action(
                "printer_select",
                "Printer Setup",
                "Choose a printer and keep it for this session",
                self._choose_printer,
            )
        )
        menu.addAction(
            self._action(
                "page_setup",
                "Page Setup",
                "Choose page size, margins, and paper setup",
                self._set_up_page,
            )
        )
        menu.addAction(
            self._action(
                "print_font",
                "Print Font",
                "Choose the print font family, size, and weight for this report",
                self._choose_print_font,
            )
        )
        menu.addSeparator()
        views = QActionGroup(self)
        for icon, text, mode in (
            ("view_single_page", "Single Page", ViewMode.SinglePageView),
            ("view_facing_pages", "Facing Pages", ViewMode.FacingPagesView),
            ("view_overview", "All Pages", ViewMode.AllPagesView),
        ):
            action = self._action(
                icon, text, text, partial(self.preview_widget.setViewMode, mode)
            )
            action.setCheckable(True)
            action.setChecked(mode == ViewMode.SinglePageView)
            views.addAction(action)
            menu.addAction(action)
        menu.addSeparator()
        for icon, text, page, shortcut, step in (
            ("page_first", "First", "first", "Home", -math.inf),
            ("page_previous", "Prev", "previous", "PgUp", -1),
            ("page_next", "Next", "next", "PgDown", 1),
            ("page_last", "Last", "last", "End", math.inf),
        ):
            action = self._action(
                icon,
                text,
                f"Go to {page} page ({shortcut})",
                partial(self._turn_pages, step),
                shortcut,
            )
            # On the window as well: a closed menu does not hear its shortcuts.
            self.addAction(action)
            menu.addAction(action)
        menu.addSeparator()
        menu.addAction(close)

        button = QToolButton(self)
        button.setObjectName("PreviewMoreButton")
        button.setText("More")
        button.setIcon(get_icon("more", widget=self))
        button.setToolTip(
            "Printer, page and font setup, page view, navigation, and close"
        )
        button.setAccessibleName("More preview actions")
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setMenu(menu)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        return button

    def _action(
        self,
        icon: str,
        text: str,
        tooltip: str,
        handler: Callable[[], object],
        shortcut: str = "",
        *,
        icon_color: str | None = None,
    ) -> QAction:
        action = QAction(get_icon(icon, widget=self, color=icon_color), text, self)
        action.setToolTip(tooltip)
        action.setShortcut(shortcut)
        # Without the "checked" value that the signal sends along.
        action.triggered.connect(lambda _checked=False: handler())
        return action

    def _add_button(self, *args, **kwargs) -> QToolButton:
        action = self._action(*args, **kwargs)
        self.toolbar.addAction(action)
        return self._button_of(action)

    def _button_of(self, action: QAction) -> QToolButton:
        button = self.toolbar.widgetForAction(action)
        assert isinstance(button, QToolButton)
        return button

    def _orientation_combo(self) -> QWidget:
        combo = self._orientation = ThemedComboBox(self)
        combo.setObjectName("PreviewOrientationCombo")
        combo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        combo.setToolTip("Choose paper orientation for this preview")
        combo.addItems(list(ORIENTATIONS))
        # Sized by the style to its longest entry and the drop-down arrow.
        combo.setSizeAdjustPolicy(combo.SizeAdjustPolicy.AdjustToContents)
        self._show_orientation()
        combo.currentTextChanged.connect(self._turn_paper)
        return combo

    def _zoom_box(self) -> QWidget:
        box = self._zoom = ThemedSpinBox(self)
        box.setObjectName("PreviewZoomSpin")
        box.setAccessibleName("Zoom percentage")
        box.setToolTip("Preview zoom percentage")
        box.setRange(10, 500)
        box.setSingleStep(10)
        box.setSuffix(" %")
        box.setKeyboardTracking(False)
        box.setFixedWidth(112)
        self._show_zoom()
        box.valueChanged.connect(
            lambda percent: self.preview_widget.setZoomFactor(percent / 100)
        )
        # Qt sends no signal when fitting the page or a wheel changes the zoom.
        timer = QTimer(self)
        timer.setInterval(150)
        timer.timeout.connect(lambda: None if box.hasFocus() else self._show_zoom())
        timer.start()
        self.finished.connect(timer.stop)
        return box

    def _page_box(self) -> QWidget:
        box = QWidget(self)
        box.setObjectName("PreviewPageNavigator")
        box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(box)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(6)
        spin = self._page = ThemedSpinBox(box)
        spin.setObjectName("PreviewPageSpin")
        spin.setRange(1, 1)
        spin.setMinimumWidth(52)
        spin.setMaximumWidth(60)
        spin.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        spin.setAccessibleName("Page number")
        spin.setToolTip("Jump directly to a page number")
        spin.valueChanged.connect(self.preview_widget.setCurrentPage)
        self._page_total = QLabel("/ 1", box)
        layout.addWidget(spin)
        layout.addWidget(self._page_total)
        return box

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        # A few buttons as icons keep More and Close in view: the toolbar
        # scrolls sideways when it does not fit, which hides its last buttons.
        self._show_captions(self.width() >= self._full_width)

    def _show_captions(self, shown: bool) -> None:
        style = (
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            if shown
            else Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        for button in self._compactable:
            button.setToolButtonStyle(style)
        self.toolbar.setMinimumWidth(0)
        layout = self.toolbar.layout()
        assert layout is not None
        layout.invalidate()
        self.toolbar.setMinimumWidth(self.toolbar.sizeHint().width())

    # --- The page --------------------------------------------------------

    def _paint(self, printer: QPrinter) -> None:
        try:
            self._manager.paint(printer, self._payload)
        except PrintLayoutError as exc:
            # Print and Export PDF refuse with the same words.
            paint_notice(printer, str(exc))
        # The canvas reads the page layout next and greys out whatever is in the
        # margins. A bar list uses the bottom one, so it stays open until then.
        self._restore_margin = open_bottom_margin(printer)

    def _preview_changed(self) -> None:
        if self._restore_margin is not None:
            self._restore_margin()
            self._restore_margin = None
        self._show_orientation()
        self._show_zoom()
        pages = max(1, self.preview_widget.pageCount())
        self._page.blockSignals(True)
        self._page.setMaximum(pages)
        self._page.setValue(self.preview_widget.currentPage())
        self._page.blockSignals(False)
        self._page_total.setText(f"/ {pages}")

    def _show_orientation(self) -> None:
        # Printer Setup and Page Setup can turn the paper too.
        page = printer_page_settings(self._manager.printer)
        self._orientation.blockSignals(True)
        self._orientation.setCurrentText(page.orientation)
        self._orientation.blockSignals(False)

    def _show_zoom(self) -> None:
        self._zoom.blockSignals(True)
        self._zoom.setValue(round(self.preview_widget.zoomFactor() * 100))
        self._zoom.blockSignals(False)

    def _refresh_and_focus(self) -> None:
        self.preview_widget.updatePreview()
        self.raise_()
        self.activateWindow()
        self.preview_widget.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def _zoom_in(self) -> None:
        self._change_zoom(1.10)

    def _zoom_out(self) -> None:
        self._change_zoom(1 / 1.10)

    def _change_zoom(self, factor: float) -> None:
        view = self.preview_widget
        view.setZoomMode(ZoomMode.CustomZoom)
        view.setZoomFactor(min(5.0, max(0.1, view.zoomFactor() * factor)))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Zoom with Ctrl and the mouse wheel; the wheel alone scrolls."""
        if (
            isinstance(event, QWheelEvent)
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            turned = event.angleDelta().y()
            if turned:
                self._change_zoom(1.10 if turned > 0 else 1 / 1.10)
            return True
        return super().eventFilter(watched, event)

    def _turn_pages(self, step: float) -> None:
        view = self.preview_widget
        page = min(max(view.currentPage() + step, 1), view.pageCount())
        view.setCurrentPage(int(page))

    # --- Choices ---------------------------------------------------------

    def _show_tunch(self, shown: bool) -> None:
        assert self._payload.with_tunch is not None
        self._manager.show_tunch = shown
        self._payload = self._payload.with_tunch(shown)
        self.preview_widget.updatePreview()

    def _turn_paper(self, orientation: str) -> None:
        before = printer_page_settings(self._manager.printer)
        self._manager.printer.setPageOrientation(ORIENTATIONS[orientation])
        self._page_was_set_up(before, margins=False)

    def _choose_printer(self) -> None:
        printer = self._manager.printer
        before = printer_page_settings(printer)
        dialog = QPrintDialog(printer, self)
        # Reports are always printed whole, so a page range would be ignored.
        dialog.setOption(QAbstractPrintDialog.PrintDialogOption.PrintPageRange, False)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name = printer.printerName().strip()
        if name:
            get_app_settings().set(SettingsKey.PRINT_DEFAULT_PRINTER, name)
        self._page_was_set_up(before, margins=False)

    def _set_up_page(self) -> None:
        before = printer_page_settings(self._manager.printer)
        dialog = QPageSetupDialog(self._manager.printer, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._page_was_set_up(before, margins=True)

    def _page_was_set_up(self, before, *, margins: bool) -> None:
        """Save what the user just changed, and show it.

        A printer raises margins to its own minimum. Where the user could not
        choose them, a new margin is the printer's and not worth keeping.
        """
        after = printer_page_settings(self._manager.printer)
        if not margins:
            after = replace(after, margins=before.margins)
        save_print_page_changes(get_app_settings(), before, after)
        self.preview_widget.updatePreview()

    def _choose_print_font(self) -> None:
        dialog = CustomFontDialog(self._manager.print_font, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._manager.set_print_font(dialog.get_selected_font())
            self.preview_widget.updatePreview()

    def _save_view_choices(self) -> None:
        """Save the Tunch column and the zoom if they were changed here."""
        settings = get_app_settings()
        if self._manager.show_tunch != self._opened_with_tunch:
            settings.set(SettingsKey.PRINT_SHOW_TUNCH, self._manager.show_tunch)
        mode = self.preview_widget.zoomMode()
        opened, factor = self._opened_zoom, self.preview_widget.zoomFactor()
        if mode == ZoomMode.FitToWidth:
            # Its factor follows the window, so fit-width is the absence of one.
            if opened is not None:
                settings.remove(SettingsKey.PRINT_PREVIEW_ZOOM)
        elif (
            mode != ZoomMode.CustomZoom
            or opened is None
            or not math.isclose(factor, opened, rel_tol=1e-3)
        ):
            settings.set(SettingsKey.PRINT_PREVIEW_ZOOM, factor)

    # --- Output ----------------------------------------------------------

    def print_report(self) -> None:
        self.outcome = self._manager.quick_print(self._payload)
        if self.outcome.succeeded:
            self.accept()
        elif not self.outcome.cancelled:
            QMessageBox.critical(self, "Print Failed", self.outcome.message)

    def export_pdf(self) -> None:
        settings = get_app_settings()
        suggested = self._payload.file_name
        folder = settings.get_text(SettingsKey.PRINT_LAST_EXPORT_DIR)
        if folder and os.path.isdir(folder):
            suggested = os.path.join(folder, suggested)
        path, _ = QFileDialog.getSaveFileName(
            self, "Save as PDF", suggested, "PDF Files (*.pdf)"
        )
        if not path:
            return
        outcome = self._manager.export_pdf(self._payload, path)
        if outcome.succeeded:
            settings.set(
                SettingsKey.PRINT_LAST_EXPORT_DIR, os.path.dirname(outcome.output_path)
            )
            QMessageBox.information(self, "Saved", outcome.message)
        else:
            QMessageBox.critical(self, "Export Failed", outcome.message)
