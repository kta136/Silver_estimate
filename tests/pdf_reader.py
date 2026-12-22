"""Read printed PDF files back in tests.

Qt's own PDF reader is in the large PySide6-Addons package, which the
application does not need. pypdfium2 wraps the same PDFium engine.
"""

from dataclasses import dataclass

import pypdfium2


@dataclass(frozen=True)
class PdfPage:
    """One printed page; lengths are in points."""

    text: str
    width: float
    height: float
    text_right: float


def read_pdf(path) -> tuple[PdfPage, ...]:
    with pypdfium2.PdfDocument(path) as document:
        return tuple(_read_page(page) for page in document)


def _read_page(page) -> PdfPage:
    width, height = page.get_size()
    content = page.get_textpage()
    rights = [content.get_rect(index)[2] for index in range(content.count_rects())]
    return PdfPage(
        text=content.get_text_range(),
        width=width,
        height=height,
        text_right=max(rights, default=0.0),
    )
