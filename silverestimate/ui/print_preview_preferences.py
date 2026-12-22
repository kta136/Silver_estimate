"""Typed persistence boundary for print-preview preferences."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from typing import Callable

from PySide6.QtGui import QPageLayout
from PySide6.QtPrintSupport import QPrinter, QPrintPreviewWidget

from silverestimate.infrastructure.settings import SettingsKey, get_app_settings

from .print_page_settings import DEFAULT_PREVIEW_ZOOM, save_page_layout_changes

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreviewZoomPreference:
    """Normalized preview zoom preference."""

    use_fit_width: bool
    factor: float = DEFAULT_PREVIEW_ZOOM


class PrintPreviewPreferences:
    """Load and persist preview state without owning preview widgets."""

    def __init__(
        self,
        *,
        persist_tunch_visibility: Callable[[bool], None] | None = None,
    ) -> None:
        self._persist_tunch_visibility = persist_tunch_visibility

    def load_zoom(self) -> PreviewZoomPreference:
        settings = get_app_settings()
        has_saved_zoom = settings.contains(SettingsKey.PRINT_PREVIEW_ZOOM)
        if not has_saved_zoom:
            return PreviewZoomPreference(use_fit_width=True)

        zoom_factor = settings.get_float(
            SettingsKey.PRINT_PREVIEW_ZOOM,
            DEFAULT_PREVIEW_ZOOM,
            minimum=0.1,
            maximum=5.0,
        )
        return PreviewZoomPreference(
            use_fit_width=False,
            factor=zoom_factor,
        )

    def apply_initial_zoom(
        self, preview_widget: QPrintPreviewWidget
    ) -> PreviewZoomPreference:
        """Open at the saved zoom and return it, to notice a change on closing."""
        preference = self.load_zoom()
        if preference.use_fit_width:
            preview_widget.setZoomMode(QPrintPreviewWidget.ZoomMode.FitToWidth)
        else:
            preview_widget.setZoomMode(QPrintPreviewWidget.ZoomMode.CustomZoom)
            preview_widget.setZoomFactor(preference.factor)
        return preference

    def save_changed_zoom(
        self,
        preview_widget: QPrintPreviewWidget,
        opened_at: PreviewZoomPreference,
    ) -> None:
        """Remember the zoom only if the user changed it in this preview."""
        settings = get_app_settings()
        mode = preview_widget.zoomMode()
        if mode == QPrintPreviewWidget.ZoomMode.FitToWidth:
            # Its factor follows the window, so fit-width is the absence of one.
            if not opened_at.use_fit_width:
                settings.remove(SettingsKey.PRINT_PREVIEW_ZOOM)
            return
        factor = float(preview_widget.zoomFactor())
        if (
            mode == QPrintPreviewWidget.ZoomMode.CustomZoom
            and not opened_at.use_fit_width
            and math.isclose(factor, opened_at.factor, rel_tol=1e-3)
        ):
            return
        settings.set(SettingsKey.PRINT_PREVIEW_ZOOM, factor)

    def remember_page_layout_changes(
        self,
        before: QPageLayout,
        after: QPageLayout,
        *,
        include_margins: bool = True,
    ) -> None:
        """Keep the page choices the user just made in the preview."""
        save_page_layout_changes(
            get_app_settings(), before, after, include_margins=include_margins
        )

    def remember_tunch_visibility(self, visible: bool) -> None:
        get_app_settings().set(SettingsKey.PRINT_SHOW_TUNCH, bool(visible))
        if self._persist_tunch_visibility is not None:
            self._persist_tunch_visibility(bool(visible))

    def remember_selected_printer(self, printer: QPrinter) -> None:
        try:
            printer_name = printer.printerName().strip()
            if printer_name:
                get_app_settings().set(
                    SettingsKey.PRINT_DEFAULT_PRINTER,
                    printer_name,
                )
        except Exception as exc:
            LOGGER.debug("Failed to persist selected printer name: %s", exc)

    def default_pdf_path(self, suggested_filename: str) -> str:
        settings = get_app_settings()
        last_export_dir = settings.get_text(
            SettingsKey.PRINT_LAST_EXPORT_DIR,
        )
        if last_export_dir and os.path.isdir(last_export_dir):
            return os.path.join(last_export_dir, suggested_filename)
        return suggested_filename

    def remember_export_directory(self, directory: str) -> None:
        get_app_settings().set(SettingsKey.PRINT_LAST_EXPORT_DIR, directory)


__all__ = ["PreviewZoomPreference", "PrintPreviewPreferences"]
