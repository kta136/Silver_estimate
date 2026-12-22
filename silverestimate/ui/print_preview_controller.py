"""Composition root for the print-preview workspace."""

from __future__ import annotations

import logging
from typing import Callable

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtPrintSupport import QPrinter, QPrintPreviewWidget

from .print_payload_builder import PrintDocument, PrintPreviewPayload
from .print_preview_dialog import PrintPreviewDialog
from .print_preview_navigation import PrintPreviewNavigationController
from .print_preview_output import (
    PrintOutputOutcome,
    PrintOutputService,
    PrintPreviewOutputController,
)
from .print_preview_page_setup import PrintPreviewPageSetupController
from .print_preview_preferences import (
    PreviewZoomPreference,
    PrintPreviewPreferences,
)
from .print_preview_session import PrintPreviewSession
from .print_preview_toolbar import PrintPreviewToolbarBuilder
from .window_sizing import resize_to_available_screen

LOGGER = logging.getLogger(__name__)


class PrintPreviewController:
    """Compose and run a print-preview session."""

    def __init__(
        self,
        *,
        printer: QPrinter,
        render_document: Callable[[QPrinter, PrintDocument], None],
        persist_tunch_visibility: Callable[[bool], None] | None = None,
        get_print_font: Callable[[], QFont] | None = None,
        persist_print_font: Callable[[QFont], None] | None = None,
    ) -> None:
        self._printer = printer
        self._preferences = PrintPreviewPreferences(
            persist_tunch_visibility=persist_tunch_visibility,
        )
        self._navigation = PrintPreviewNavigationController()
        self._page_setup = PrintPreviewPageSetupController(
            printer=printer,
            preferences=self._preferences,
        )
        output_service = PrintOutputService(
            printer=printer,
            render_document=render_document,
        )
        self._output_controller = PrintPreviewOutputController(
            service=output_service,
            preferences=self._preferences,
        )
        self._toolbar_builder = PrintPreviewToolbarBuilder(
            navigation=self._navigation,
            page_setup=self._page_setup,
            output=self._output_controller,
            get_print_font=get_print_font,
            persist_print_font=persist_print_font,
        )
        self._render_document = render_document

    def open_preview(
        self,
        payload: PrintPreviewPayload,
        *,
        parent_widget=None,
    ) -> PrintOutputOutcome:
        """Open a preview and report printing separately from PDF export/closing."""
        preview = PrintPreviewDialog(self._printer, parent_widget)
        preview.setWindowTitle(payload.title)
        session = PrintPreviewSession(
            preview=preview,
            payload=payload,
            render_document=self._render_document,
        )
        session.bind_renderer()

        preview_widget = session.preview_widget
        opened_zoom = self._preferences.apply_initial_zoom(preview_widget)
        self._navigation.install_ctrl_wheel_zoom(preview, preview_widget)
        try:
            self._toolbar_builder.build(session, parent_widget)
        except Exception as exc:
            LOGGER.warning("Could not augment preview toolbar: %s", exc, exc_info=True)

        resize_to_available_screen(
            preview,
            preferred_width=1280,
            preferred_height=820,
            margin=24,
        )
        preview.showMaximized()
        PrintPreviewSession.focus(preview, preview_widget)

        def refresh_and_focus() -> None:
            session.refresh()
            PrintPreviewSession.focus(preview, preview_widget)

        QTimer.singleShot(0, preview, refresh_and_focus)
        try:
            preview.exec()
            self._remember_view_choices(preview_widget, opened_zoom, payload, session)
        finally:
            # Its parent is a long-lived screen, which would keep every preview.
            preview.deleteLater()
        return session.print_outcome

    def _remember_view_choices(
        self,
        preview_widget: QPrintPreviewWidget,
        opened_zoom: PreviewZoomPreference,
        opened_payload: PrintPreviewPayload,
        session: PrintPreviewSession,
    ) -> None:
        """Save the zoom and Tunch column if they were changed in the preview."""
        try:
            self._preferences.save_changed_zoom(preview_widget, opened_zoom)
            show_tunch = session.payload.show_tunch
            if show_tunch != opened_payload.show_tunch:
                self._preferences.remember_tunch_visibility(show_tunch)
        except Exception as exc:
            LOGGER.warning("Could not save the preview choices: %s", exc)


__all__ = ["PrintPreviewController"]
