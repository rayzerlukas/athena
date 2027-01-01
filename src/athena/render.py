"""Render a PDF page as an image, for the connector's `view_page`.

Extracted text loses what is drawn: diagrams, circuits, handwriting, and the bar over a
negated variable. Claude reads those from the image instead.

Connector results are limited in size (about 150,000 characters in claude.ai, and images
travel as base64), so a page is encoded as the smaller of PNG and JPEG and rendered
smaller until it fits.
"""

import io
import threading
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

MAX_BYTES = 100_000
"""Size of the encoded image; base64 adds a third."""
LONG_EDGES = (1568, 1280, 1024, 800, 600)
"""Pixels of the page's longer side, tried in this order. Claude scales larger images down."""
COLORS = 32
JPEG_QUALITY = 70

_LOCK = threading.Lock()
"""PDFium is not thread-safe."""


class RenderError(ValueError):
    """A page that cannot be rendered (message for the user)."""


@dataclass(frozen=True)
class RenderedPage:
    data: bytes
    format: str
    """`png` or `jpeg`."""
    page_count: int


def _encode(image: Image.Image) -> tuple[bytes, str]:
    """PNG with few colours (text, line art) or JPEG (photos, scans), whichever is smaller."""
    png, jpeg = io.BytesIO(), io.BytesIO()
    image.quantize(COLORS).save(png, "PNG", optimize=True)
    image.save(jpeg, "JPEG", quality=JPEG_QUALITY)
    return min((png.getvalue(), "png"), (jpeg.getvalue(), "jpeg"), key=lambda e: len(e[0]))


def render_page(path: Path, page: int, max_bytes: int = MAX_BYTES) -> RenderedPage:
    """Render page `page` (1-based) of the PDF at `path`. Blocking: call it in a thread."""
    with _LOCK:
        try:
            document = pdfium.PdfDocument(path)
        except pdfium.PdfiumError as e:
            raise RenderError("The PDF cannot be opened (damaged or password-protected).") from e
        try:
            count = len(document)
            if not 1 <= page <= count:
                raise RenderError(f"Page {page} does not exist; the document has {count} pages.")
            try:
                sheet = document[page - 1]
                longest = max(sheet.get_size())
                for edge in LONG_EDGES:
                    image = sheet.render(scale=edge / longest).to_pil().convert("RGB")
                    data, kind = _encode(image)
                    if len(data) <= max_bytes:
                        return RenderedPage(data, kind, count)
            except (pdfium.PdfiumError, ZeroDivisionError) as e:
                raise RenderError(f"Page {page} cannot be rendered.") from e
            raise RenderError(f"Page {page} is too large to return as an image.")
        finally:
            document.close()
