"""Log every error that no code handled, and tell the user about it."""

from __future__ import annotations

import logging
import sys
import threading
import time
from types import TracebackType

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication, QMessageBox

# An error in painting or in a timer repeats many times a second.
QUIET_SECONDS = 60.0

_Place = tuple[str, int]


class UnhandledErrorReporter(QObject):
    """Replace Python's console-only report, which a windowed app never shows.

    Qt hands an exception that escapes a slot to ``sys.excepthook`` and carries on,
    so without this the action simply stops halfway with no message and no log line.
    """

    _failed = Signal(str)

    def __init__(self, logger: logging.Logger) -> None:
        super().__init__()
        self._logger = logger
        self._last_reported: dict[_Place, float] = {}
        self._showing = False
        self._previous_hook = sys.excepthook
        self._previous_thread_hook = threading.excepthook
        # Queued: the error may come from a worker thread or from inside a paint.
        self._failed.connect(self._show, Qt.ConnectionType.QueuedConnection)

    def install(self) -> None:
        self._previous_hook = sys.excepthook
        self._previous_thread_hook = threading.excepthook
        sys.excepthook = self.report
        threading.excepthook = self._report_thread

    def uninstall(self) -> None:
        sys.excepthook = self._previous_hook
        threading.excepthook = self._previous_thread_hook

    def report(
        self,
        kind: type[BaseException],
        error: BaseException,
        trace: TracebackType | None,
    ) -> None:
        if not issubclass(kind, Exception):
            self._previous_hook(kind, error, trace)
            return
        now = time.monotonic()
        place = _raised_at(trace)
        last = self._last_reported.get(place)
        if last is not None and now - last < QUIET_SECONDS:
            return
        self._last_reported[place] = now
        self._logger.critical("Unhandled error", exc_info=(kind, error, trace))
        self._failed.emit(f"{kind.__name__}: {error}")

    def _report_thread(self, args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None:
            self.report(args.exc_type, args.exc_value, args.exc_traceback)

    @Slot(str)
    def _show(self, reason: str) -> None:
        if self._showing:
            return
        self._showing = True
        try:
            QMessageBox.warning(
                QApplication.activeWindow(),
                "Something Went Wrong",
                "The last action may not have finished. Check what is on screen "
                "before you continue.\n\n"
                f"The full details are in the log.\n\nDetails: {reason}",
            )
        finally:
            self._showing = False


def _raised_at(trace: TracebackType | None) -> _Place:
    if trace is None:
        return "", 0
    while trace.tb_next is not None:
        trace = trace.tb_next
    return trace.tb_frame.f_code.co_filename, trace.tb_lineno


__all__ = ["UnhandledErrorReporter"]
