"""Tests for PyMuPDF PDF rendering and Atom OPDS catalog generation."""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from pathlib import Path

import fitz
from PIL import Image

from kindle_desk_hub.e_ink_renderer import DEFAULT_HEIGHT, DEFAULT_WIDTH
from kindle_desk_hub.pdf_engine import build_opds_catalog_xml, list_pdf_documents, render_pdf_page_frame


def create_sample_pdf(output_path: Path, page_count: int = 3) -> None:
    """Create a real multi-page PDF document via PyMuPDF for test assertions."""
    pdf_doc = fitz.open()
    for page_idx in range(page_count):
        page = pdf_doc.new_page(width=595, height=842)
        page.insert_text((72, 100), f"Kindle Desk Hub Test Page {page_idx + 1}", fontsize=24)
    pdf_doc.set_metadata({"title": "Engineering Field Manual"})
    pdf_doc.save(str(output_path))
    pdf_doc.close()


def test_pdf_listing_rendering_and_page_clamping(tmp_path: Path) -> None:
    """PyMuPDF renders pages to 1072x1448 grayscale PNG and clamps out-of-range pages."""
    pdfs_dir = tmp_path / "pdfs"
    pdfs_dir.mkdir()
    sample_pdf = pdfs_dir / "manual.pdf"
    create_sample_pdf(sample_pdf, page_count=3)

    listed = list_pdf_documents(pdfs_dir)
    assert len(listed) == 1
    assert listed[0].title == "Engineering Field Manual"
    assert listed[0].page_count == 3

    rendered_frame, clamped_page, total_pages = render_pdf_page_frame(sample_pdf, page_index=99)
    assert total_pages == 3
    assert clamped_page == 2
    with Image.open(io.BytesIO(rendered_frame.png_bytes)) as opened_image:
        assert opened_image.size == (DEFAULT_WIDTH, DEFAULT_HEIGHT)
        assert opened_image.mode == "L"


def test_opds_xml_feed_for_koreader(tmp_path: Path) -> None:
    """OPDS feed produces valid Atom XML with acquisition links to PC PDFs."""
    pdfs_dir = tmp_path / "pdfs"
    pdfs_dir.mkdir()
    create_sample_pdf(pdfs_dir / "wireless guide.pdf", page_count=2)

    docs = list_pdf_documents(pdfs_dir)
    opds_xml = build_opds_catalog_xml("http://10.10.33.207:8787", docs)

    root = ET.fromstring(opds_xml)
    atom_ns = {"atom": "http://www.w3.org/2005/Atom"}
    entries = root.findall("atom:entry", atom_ns)
    assert len(entries) == 1
    link_elem = entries[0].find("atom:link", atom_ns)
    assert link_elem is not None
    assert link_elem.attrib["href"] == "http://10.10.33.207:8787/files/pdfs/wireless%20guide.pdf"
    assert link_elem.attrib["type"] == "application/pdf"
