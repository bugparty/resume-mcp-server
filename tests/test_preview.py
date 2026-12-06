"""Page previews. Only the LaTeX compile service is faked; the PDF is really
rasterised, including content that falls outside the page."""

from __future__ import annotations

import asyncio
import base64
import io
from pathlib import Path

import pytest
from fastmcp import Client
from PIL import Image

from resume_platform import page_preview, publishing
from resume_platform.infrastructure.filesystem import get_output_fs, get_resume_fs
from resume_platform.interfaces.mcp import server
from resume_platform.paths import EXAMPLE_RESUME_PATH

A4 = (595.0, 842.0)
CM = 72 / 2.54
MARGINS = page_preview.Margins(left=1.4, top=0.8, right=1.4, bottom=1.8)


def make_pdf(pages: int = 1, inherit_size: bool = False) -> bytes:
    """A4 pages, each with a black bar running 30pt past the right edge."""
    bar = b"0 0 0 rg 500 400 125 20 re f"
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(pages))
    # XeTeX output declares the size once on the parent node.
    size = "/MediaBox [0 0 595 842]"
    on_tree, on_page = (size, "") if inherit_size else ("", size)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {pages} {on_tree} >>".encode(),
    ]
    for i in range(pages):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R {on_page} "
            f"/Contents {4 + 2 * i} 0 R >>".encode()
        )
        objects.append(
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(bar), bar),
        )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    out += b"startxref\n%d\n%%%%EOF\n" % xref
    return bytes(out)


def pixel(image: Image.Image, x: float, y: float) -> tuple[int, int, int]:
    """Colour at a PDF point, given the padding around the page."""
    scale = page_preview.DPI / 72
    pad = page_preview.PADDING_CM * CM
    return image.getpixel((round((x + pad) * scale), round((A4[1] - y + pad) * scale)))


def decode(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


@pytest.mark.parametrize("inherit_size", [False, True])
def test_content_outside_the_page_stays_visible(inherit_size) -> None:
    total, (png,) = page_preview.render_pages(make_pdf(1, inherit_size), MARGINS)
    image = decode(png)

    assert total == 1
    scale = page_preview.DPI / 72
    pad = 2 * page_preview.PADDING_CM * CM
    assert image.width == pytest.approx((A4[0] + pad) * scale, abs=2)
    assert image.height == pytest.approx((A4[1] + pad) * scale, abs=2)
    # The bar is solid both on the page and past its right edge.
    assert max(pixel(image, 560, 410)) < 60
    assert max(pixel(image, 615, 410)) < 60
    # Off the page is tinted, so it cannot be mistaken for paper.
    assert pixel(image, 615, 600) == page_preview.OUTSIDE_TINT
    assert pixel(image, 300, 600) == (255, 255, 255)


def test_page_edge_and_text_area_are_drawn() -> None:
    _, (png,) = page_preview.render_pages(make_pdf(), MARGINS)
    image = decode(png)
    colours = {colour for _, colour in image.getcolors(1_000_000)}

    assert page_preview.PAGE_EDGE in colours
    assert page_preview.TEXT_AREA in colours
    assert pixel(image, A4[0], 600) == page_preview.PAGE_EDGE
    boundary = round(
        (A4[0] - MARGINS.right * CM + page_preview.PADDING_CM * CM)
        * page_preview.DPI
        / 72
    )
    # Drawn just outside the text area, so it never covers aligned text.
    column = boundary + page_preview.FRAME_GAP
    assert image.getpixel((boundary, 200)) == (255, 255, 255)
    dashes = [image.getpixel((column, y)) for y in range(200, 400)]
    assert page_preview.TEXT_AREA in dashes
    assert (255, 255, 255) in dashes, "the text area line is dashed"


def test_only_the_first_pages_are_rendered() -> None:
    total, images = page_preview.render_pages(make_pdf(5), MARGINS)
    assert total == 5
    assert len(images) == page_preview.MAX_PAGES


def test_margins_come_from_the_rendered_latex() -> None:
    latex = r"\geometry{left=1.4cm, top=.8cm, right=1.5cm, bottom=1.8cm, footskip=.5cm}"
    assert page_preview.parse_margins(latex) == page_preview.Margins(
        left=1.4, top=0.8, right=1.5, bottom=1.8
    )
    with pytest.raises(RuntimeError, match="geometry"):
        page_preview.parse_margins(r"\documentclass{article}")


@pytest.fixture
def fake_compile(monkeypatch):
    def compile_(tex_path: Path) -> Path:
        pdf = tex_path.with_suffix(".pdf")
        pdf.write_bytes(make_pdf(2))
        return pdf

    monkeypatch.setattr(publishing, "compile_tex_remote", compile_)


def test_preview_tool_returns_images_and_saves_nothing(fake_compile) -> None:
    async def go():
        async with Client(server.mcp) as client:
            return await client.call_tool("preview_resume", {"version_name": "resume"})

    result = asyncio.run(go())
    summary, *images = result.content

    assert "2 page" in summary.text
    assert "does not print" not in summary.text
    assert [block.type for block in images] == ["image", "image"]
    assert images[0].mimeType == "image/png"
    assert decode(base64.b64decode(images[0].data)).width > 600
    assert get_output_fs().listdir(".") == []


def test_preview_names_what_the_template_leaves_out(fake_compile) -> None:
    get_resume_fs().writebytes("example.xml", EXAMPLE_RESUME_PATH.read_bytes())
    total, pages, warnings = publishing.build_preview("example")
    assert (total, len(pages)) == (2, 2)
    assert "awesome-cv does not print header/image" in warnings

    async def go():
        async with Client(server.mcp) as client:
            return await client.call_tool("preview_resume", {"version_name": "example"})

    note = asyncio.run(go()).content[0].text
    assert "awesome-cv does not print header/image" in note
