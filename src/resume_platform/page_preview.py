"""PDF pages as PNG images with their boundaries marked.

A normal render crops at the page edge, hiding exactly the text that ran off
it. Here the canvas is widened first, the off-page area is tinted, and two
frames are drawn: the page edge (solid red) and the text area (dashed blue).
"""

from __future__ import annotations

import io
import re
import threading
from dataclasses import dataclass

import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageDraw

DPI = 100
PADDING_CM = 2.0
MAX_PAGES = 3
PAGE_EDGE = (220, 0, 0)
TEXT_AREA = (0, 110, 255)
OUTSIDE_TINT = (255, 228, 228)
DASH, GAP = 8, 6
FRAME_GAP = 3
POINTS_PER_CM = 72 / 2.54

# PDFium is not thread-safe, and sync tools run on worker threads.
_PDFIUM_LOCK = threading.Lock()


@dataclass(frozen=True)
class Margins:
    """Page margins in centimetres."""

    left: float
    top: float
    right: float
    bottom: float


def parse_margins(latex: str) -> Margins:
    """Margins from the last ``\\geometry{...}`` in ``latex`` (the one in force)."""
    blocks = re.findall(r"^[^%\n]*\\geometry\{([^}]*)\}", latex, re.MULTILINE)
    values = dict(re.findall(r"(\w+)\s*=\s*([\d.]+)cm", blocks[-1])) if blocks else {}
    try:
        return Margins(
            **{side: float(values[side]) for side in ("left", "top", "right", "bottom")}
        )
    except KeyError as exc:
        raise RuntimeError(
            "Cannot mark the text area: the LaTeX needs a \\geometry{...} with "
            "left, top, right and bottom margins in cm."
        ) from exc


def _dashed_frame(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    for x in range(x0, x1, DASH + GAP):
        for y in (y0, y1):
            draw.rectangle((x, y, min(x + DASH, x1), y + 1), fill=TEXT_AREA)
    for y in range(y0, y1, DASH + GAP):
        for x in (x0, x1):
            draw.rectangle((x, y, x + 1, min(y + DASH, y1)), fill=TEXT_AREA)


def _render_page(page: pdfium.PdfPage, margins: Margins) -> bytes:
    # get_bbox, unlike get_cropbox, sees a size inherited from the page tree.
    left, bottom, right, top = page.get_bbox()
    pad = PADDING_CM * POINTS_PER_CM
    wider = (left - pad, bottom - pad, right + pad, top + pad)
    page.set_mediabox(*wider)
    page.set_cropbox(*wider)
    scale = DPI / 72
    image = page.render(scale=scale).to_pil().convert("RGB")

    def px(points: float) -> int:
        return round(points * scale)

    width, height = right - left, top - bottom
    edge = (px(pad), px(pad), px(pad + width), px(pad + height))
    tint = Image.new("RGB", image.size, OUTSIDE_TINT)
    ImageDraw.Draw(tint).rectangle(edge, fill=(255, 255, 255))
    # Multiplying tints the blank background and leaves dark text readable.
    image = ImageChops.multiply(image, tint)

    draw = ImageDraw.Draw(image)
    draw.rectangle(edge, outline=PAGE_EDGE, width=2)
    # FRAME_GAP pixels outwards, so the line never covers text on the margin.
    _dashed_frame(
        draw,
        (
            px(pad + margins.left * POINTS_PER_CM) - FRAME_GAP,
            px(pad + margins.top * POINTS_PER_CM) - FRAME_GAP,
            px(pad + width - margins.right * POINTS_PER_CM) + FRAME_GAP,
            px(pad + height - margins.bottom * POINTS_PER_CM) + FRAME_GAP,
        ),
    )
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def render_pages(pdf: bytes, margins: Margins) -> tuple[int, list[bytes]]:
    """``(total page count, PNGs of the first MAX_PAGES pages)``."""
    with _PDFIUM_LOCK:
        document = pdfium.PdfDocument(pdf)
        try:
            total = len(document)
            images = [
                _render_page(document[index], margins)
                for index in range(min(total, MAX_PAGES))
            ]
        finally:
            document.close()
    return total, images


def describe(total: int, shown: int, warnings: list[str] | None = None) -> str:
    """What the reader of the images needs to know to interpret them."""
    left_out = "".join(f"\nWarning: {warning}" for warning in warnings or [])
    return (
        f"The resume is {total} page(s); showing {shown}. Solid red frame: page "
        "edge; anything on the tinted area outside it is cut off in the PDF. "
        "Dashed blue frame: text area; body text crossing it has overflowed "
        "the margins (a footer below it is normal). Content more than "
        f"{PADDING_CM:g} cm off the page is not shown.{left_out}"
    )
