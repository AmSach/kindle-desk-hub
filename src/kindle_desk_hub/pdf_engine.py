"""PDF page rendering and OPDS wireless catalog generation for KOReader & Desk Hub.

Uses PyMuPDF (fitz) to render any PDF page from the user's PC cleanly into
1072x1448 e-ink PNG frames, and exposes an Atom OPDS feed so KOReader can
browse and download full PDFs over Wi-Fi.
"""

from __future__ import annotations

import html
import io
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import fitz
from PIL import Image, ImageDraw, ImageEnhance, ImageOps

from kindle_desk_hub.e_ink_renderer import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    OrientationMode,
    RenderedFrame,
    build_frame_pair,
    load_font,
    resolve_canvas_dimensions,
    truncate_line_with_ellipsis,
)


@dataclass(frozen=True)
class PdfDocumentInfo:
    """Metadata summary for a PDF stored in the PC library folder."""

    filename: str
    title: str
    page_count: int
    file_size_bytes: int
    modified_iso: str


def _read_single_pdf_info(pdf_path: Path) -> PdfDocumentInfo | None:
    """Extract metadata and page count for one PDF file, returning None on corrupt PDFs."""
    stat_result = pdf_path.stat()
    modified_iso = datetime.fromtimestamp(stat_result.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    extracted_title = pdf_path.stem
    try:
        with fitz.open(pdf_path) as document:
            page_count = len(document)
            meta_title = (document.metadata or {}).get("title", "").strip()
            if meta_title:
                extracted_title = meta_title
    except Exception:
        return None

    return PdfDocumentInfo(
        filename=pdf_path.name,
        title=extracted_title,
        page_count=page_count,
        file_size_bytes=stat_result.st_size,
        modified_iso=modified_iso,
    )


def list_pdf_documents(pdfs_dir: Path) -> list[PdfDocumentInfo]:
    """Scan pdfs_dir and return sorted metadata for valid PDF files."""
    # Step 1: Collect PDF files sorted alphabetically by filename.
    if not pdfs_dir.is_dir():
        return []

    discovered: list[PdfDocumentInfo] = []
    for pdf_path in sorted(pdfs_dir.glob("*.pdf"), key=lambda path_item: path_item.name.lower()):
        doc_info = _read_single_pdf_info(pdf_path)
        if doc_info is not None:
            discovered.append(doc_info)
    return discovered


def render_pdf_page_frame(
    pdf_path: Path,
    page_index: int,
    contrast_boost: float = 1.25,
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
    orientation: OrientationMode = "portrait",
) -> tuple[RenderedFrame, int, int]:
    """Render one PDF page cleanly onto portrait or landscape e-ink PNG with page footer.

    Returns:
        Tuple of (RenderedFrame, clamped_page_index, total_pages).
    """
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)

    # Step 1: Open the PDF and clamp requested page index safely to document bounds.
    with fitz.open(pdf_path) as document:
        total_pages = max(1, len(document))
        clamped_page = min(max(0, page_index), total_pages - 1)
        pdf_page = document[clamped_page]

        # Step 2: Compute zoom factor to fit inside upright target canvas leaving a neat 44px footer strip.
        footer_height = 46
        target_width = canvas_width - 24
        target_height = canvas_height - footer_height - 16
        page_rect = pdf_page.rect
        scale_x = target_width / max(1.0, page_rect.width)
        scale_y = target_height / max(1.0, page_rect.height)
        render_scale = min(scale_x, scale_y)

        pixmap = pdf_page.get_pixmap(
            matrix=fitz.Matrix(render_scale, render_scale),
            colorspace=fitz.csGRAY,
            alpha=False,
        )
        rendered_page_image = Image.open(io.BytesIO(pixmap.tobytes("png"))).convert("L")

    # Step 3: Boost contrast gently for crisp e-ink legibility and center on pure white.
    clamped_contrast = min(2.5, max(0.8, contrast_boost))
    rendered_page_image = ImageEnhance.Contrast(rendered_page_image).enhance(clamped_contrast)
    fitted_page = ImageOps.contain(rendered_page_image, (canvas_width - 24, canvas_height - 62), method=Image.Resampling.LANCZOS)

    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    paste_x = (canvas_width - fitted_page.width) // 2
    paste_y = ((canvas_height - 46) - fitted_page.height) // 2
    canvas.paste(fitted_page, (paste_x, paste_y))

    # Step 4: Draw unobtrusive footer strip showing document name and page counter.
    draw_context = ImageDraw.Draw(canvas)
    footer_y = canvas_height - 42
    draw_context.line([(28, footer_y - 6), (canvas_width - 28, footer_y - 6)], fill=215, width=1)
    footer_font = load_font(20, "mono")
    page_counter = f"Page {clamped_page + 1} / {total_pages}"
    counter_box = draw_context.textbbox((0, 0), page_counter, font=footer_font)
    counter_width = counter_box[2] - counter_box[0]
    safe_name = truncate_line_with_ellipsis(draw_context, pdf_path.name, footer_font, canvas_width - counter_width - 88)
    draw_context.text((28, footer_y), safe_name, font=footer_font, fill=100)
    draw_context.text((canvas_width - 28 - counter_width, footer_y), page_counter, font=footer_font, fill=40)

    rendered_frame = build_frame_pair(
        upright_canvas=canvas,
        orientation=orientation,
        delta_signature=None,
        recommended_poll_ms=4000,
        full_refresh_recommended=True,
    )
    return rendered_frame, clamped_page, total_pages


def build_opds_catalog_xml(base_url: str, pdf_documents: list[PdfDocumentInfo]) -> str:
    """Build an Atom OPDS 1.2 catalog XML string consumable by KOReader."""
    # Step 1: Normalize base URL without trailing slash.
    normalized_base = base_url.rstrip("/")
    updated_now = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Step 2: Emit Atom entry elements linking each PDF for one-tap wireless download.
    entry_blocks: list[str] = []
    for document_info in pdf_documents:
        encoded_name = quote(document_info.filename)
        download_href = f"{normalized_base}/files/pdfs/{encoded_name}"
        escaped_title = html.escape(document_info.title)
        escaped_filename = html.escape(document_info.filename)
        size_mb = document_info.file_size_bytes / (1024 * 1024)
        summary_text = f"{escaped_filename} ({document_info.page_count} pages, {size_mb:.2f} MB)"

        entry_blocks.append(
            f"""  <entry>
    <title>{escaped_title}</title>
    <id>urn:kindle-desk-hub:pdf:{html.escape(encoded_name)}</id>
    <updated>{html.escape(document_info.modified_iso)}</updated>
    <summary>{summary_text}</summary>
    <link rel="http://opds-spec.org/acquisition" href="{html.escape(download_href)}" type="application/pdf"/>
  </entry>"""
        )

    joined_entries = "\n".join(entry_blocks)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opds="http://opds-spec.org/2010/catalog">
  <id>urn:kindle-desk-hub:opds:root</id>
  <title>Kindle Desk Hub - PC PDF Library</title>
  <updated>{updated_now}</updated>
  <author>
    <name>Kindle Desk Hub</name>
  </author>
  <link rel="self" href="{html.escape(normalized_base)}/opds" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>
  <link rel="start" href="{html.escape(normalized_base)}/opds" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>
{joined_entries}
</feed>
"""
