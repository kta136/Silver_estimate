"""Mutable preview-session state around an immutable print payload."""

from __future__ import annotations

import contextlib
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtPrintSupport import QPrinter, QPrintPreviewWidget
from PySide6.QtWidgets import QDialog

from .modern_print_primitives import (
    PrintLayoutError,
    open_bottom_margin,
    paint_notice,
)
from .print_payload_builder import PrintDocument, PrintPreviewPayload
from .print_preview_dialog import PrintPreviewDialog
from .print_preview_output import (
    PrintOutputOutcome,
    PrintOutputStatus,
    layout_refusal_message,
)


class PrintPreviewSession:
    """Own the active payload and preview refresh lifecycle."""

    def __init__(
        self,
        *,
        preview: PrintPreviewDialog,
        payload: PrintPreviewPayload,
        render_document: Callable[[QPrinter, PrintDocument], None],
    ) -> None:
        self.preview = preview
        self.payload = payload
        self._render_document = render_document
        self.print_outcome = PrintOutputOutcome(PrintOutputStatus.CANCELLED)
        self._restore_margin: Callable[[], None] | None = None

    @property
    def preview_widget(self) -> QPrintPreviewWidget:
        return self.preview.preview_widget

    def bind_renderer(self) -> None:
        """Render the current immutable payload whenever Qt requests a repaint."""
        self.preview_widget.paintRequested.connect(self.render)
        self.preview_widget.previewChanged.connect(self._page_shown)

    def render(self, printer: QPrinter) -> None:
        try:
            self._render_document(printer, self.payload.document)
        except PrintLayoutError as exc:
            # Print and Export PDF refuse with the same words.
            paint_notice(printer, layout_refusal_message(exc))
        # The canvas reads the page layout next and greys out whatever is in the
        # margins. A bar list uses the bottom one, so it stays open until then.
        self._restore_margin = open_bottom_margin(printer)

    def _page_shown(self) -> None:
        if self._restore_margin is not None:
            self._restore_margin()
            self._restore_margin = None

    def refresh(self) -> None:
        self.preview_widget.updatePreview()

    def replace_payload(self, payload: PrintPreviewPayload) -> None:
        self.payload = payload
        self.preview.setWindowTitle(payload.title)
        self.refresh()

    def switch_tunch_visibility(self, visible: bool) -> bool:
        if self.payload.tunch_visibility_factory is None:
            return False
        next_payload = self.payload.tunch_visibility_factory(bool(visible))
        if next_payload is None:
            return False
        self.replace_payload(next_payload)
        return True

    @staticmethod
    def focus(
        preview: QDialog,
        preview_widget: QPrintPreviewWidget | None,
    ) -> None:
        """Activate the preview and put keyboard focus on its document view."""
        try:
            preview.raise_()
            preview.activateWindow()
        except AttributeError, RuntimeError:
            return
        focus_target = preview_widget or preview
        with contextlib.suppress(AttributeError, RuntimeError):
            focus_target.setFocus(Qt.FocusReason.ActiveWindowFocusReason)


__all__ = ["PrintPreviewSession"]
