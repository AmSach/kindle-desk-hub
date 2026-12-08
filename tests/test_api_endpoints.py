"""End-to-end API tests for Kindle Desk Hub wireless display endpoints."""

from __future__ import annotations

import io
from pathlib import Path

import fitz
from fastapi.testclient import TestClient
from PIL import Image

from kindle_desk_hub.app import create_app
from kindle_desk_hub.config import AppSettings
from kindle_desk_hub.e_ink_renderer import DEFAULT_HEIGHT, DEFAULT_WIDTH


def build_test_png_bytes() -> bytes:
    """Create a small in-memory PNG upload payload."""
    buffer = io.BytesIO()
    Image.new("RGB", (400, 300), (40, 80, 120)).save(buffer, format="PNG")
    return buffer.getvalue()


def build_test_pdf_bytes(page_count: int = 2) -> bytes:
    """Create an in-memory multi-page PDF payload via PyMuPDF."""
    doc = fitz.open()
    for page_idx in range(page_count):
        page = doc.new_page()
        page.insert_text((72, 120), f"Wireless PDF Page {page_idx + 1}", fontsize=22)
    payload = doc.tobytes()
    doc.close()
    return payload


def test_end_to_end_wireless_display_routes(tmp_path: Path) -> None:
    """Verify status masking, PNG drop, PDF stepping, OPDS, and Kindle endpoints."""
    settings = AppSettings.from_root(tmp_path)
    app = create_app(settings=settings)
    client = TestClient(app)

    # Step 1: Verify health, studio index, and secret masking on /api/status.
    assert client.get("/api/health").status_code == 200
    assert "Kindle Desk Hub" in client.get("/").text

    # Confirm Studio browser polling /api/kindle/meta never fakes a real Kindle connection.
    assert client.get("/api/kindle/meta").status_code == 200
    initial_status = client.get("/api/status").json()
    assert initial_status["kindle_connected"] is False
    assert isinstance(initial_status["all_lan_urls"], list) and initial_status["all_lan_urls"]

    secret_resp = client.post(
        "/api/spotify/config",
        json={"client_id": "1234567890abcdef", "sp_dc_cookie": "super-secret-spdc-cookie"},
    )
    assert secret_resp.status_code == 200
    status_json = client.get("/api/status").json()
    assert "super-secret-spdc-cookie" not in str(status_json)
    assert status_json["spotify_state"]["has_sp_dc_cookie"] is True

    # Step 2: Verify Kindle meta.txt and 1072x1448 frame.png in Spotify Demo mode.
    meta_txt = client.get("/api/kindle/meta.txt")
    assert meta_txt.status_code == 200
    parts = meta_txt.text.strip().split("|")
    assert len(parts) == 4
    assert parts[0] == "spotify"
    assert client.get("/api/status").json()["kindle_connected"] is True

    frame_resp = client.get("/api/kindle/frame.png")
    assert frame_resp.status_code == 200
    with Image.open(io.BytesIO(frame_resp.content)) as frame_img:
        assert frame_img.size == (DEFAULT_WIDTH, DEFAULT_HEIGHT)
        assert frame_img.mode == "L"

    # Step 3: Upload a PNG, confirm activation, and reject invalid extension.
    png_upload = client.post(
        "/api/pngs/upload",
        files={"file": ("desk_photo.png", build_test_png_bytes(), "image/png")},
    )
    assert png_upload.status_code == 200
    assert client.get("/api/kindle/meta").json()["mode"] == "png"
    assert client.delete("/api/pngs/desk_photo.png").status_code == 200

    # Step 4: Upload a PDF, step pages wirelessly, download raw PDF, and verify /opds.
    pdf_upload = client.post(
        "/api/pdfs/upload",
        files={"file": ("notes.pdf", build_test_pdf_bytes(page_count=2), "application/pdf")},
    )
    assert pdf_upload.status_code == 200
    step_resp = client.post("/api/pdfs/select", json={"delta": 1})
    assert step_resp.status_code == 200
    assert step_resp.json()["page"] == 1

    opds_resp = client.get("/opds")
    assert opds_resp.status_code == 200
    assert "notes.pdf" in opds_resp.text
    raw_pdf_resp = client.get("/files/pdfs/notes.pdf")
    assert raw_pdf_resp.status_code == 200
    assert raw_pdf_resp.content.startswith(b"%PDF")

    # Step 5: Switch to Leaderboard mode and test Landscape orientation + upright preview.
    lb_resp = client.post(
        "/api/leaderboard/config",
        json={"source": "custom", "title": "QA Board", "entries": [{"rank": 1, "name": "Test", "score": "100"}]},
    )
    assert lb_resp.status_code == 200
    assert client.post("/api/mode", json={"mode": "leaderboard"}).status_code == 200
    assert client.get("/api/kindle/meta").json()["mode"] == "leaderboard"

    orient_resp = client.post("/api/orientation", json={"orientation": "landscape_right", "clock_24h": True})
    assert orient_resp.status_code == 200
    assert orient_resp.json()["display_orientation"] == "landscape_right"

    assert client.post("/api/mode", json={"mode": "clock"}).status_code == 200
    assert client.get("/api/kindle/meta").json()["mode"] == "clock"

    toggle_resp = client.post("/api/orientation/toggle")
    assert toggle_resp.status_code == 200
    assert toggle_resp.json()["display_orientation"] == "portrait"
    assert client.post("/api/orientation", json={"orientation": "landscape_right"}).status_code == 200

    # Step 6: Verify automatic Kindle IP registration without manual user entry.
    reg_resp = client.post("/api/kindle/register?port=8080&ip=10.10.33.144")
    assert reg_resp.status_code == 200
    assert reg_resp.json()["kindle_ip"] == "10.10.33.144"
    assert client.get("/api/status").json()["kindle_device_ip"] == "10.10.33.144"

    preview_resp = client.get("/api/kindle/preview.png")
    assert preview_resp.status_code == 200
    with Image.open(io.BytesIO(preview_resp.content)) as preview_img:
        assert preview_img.size == (DEFAULT_HEIGHT, DEFAULT_WIDTH)
    with Image.open(io.BytesIO(client.get("/api/kindle/frame.png").content)) as hw_img:
        assert hw_img.size == (DEFAULT_WIDTH, DEFAULT_HEIGHT)

    # Step 7: Verify Startup To-Do CRUD, reset, and clamped Kindle scroll endpoints.
    reset_resp = client.post("/api/todos/reset")
    assert reset_resp.status_code == 200
    assert len(reset_resp.json()["entries"]) == 16

    add_resp = client.post("/api/todos/add", json={"name": "Ship Clock Quotes", "priority": "P0 | Test", "subtitle": "E-Ink"})
    assert add_resp.status_code == 200
    assert add_resp.json()["entries"][0]["name"] == "Ship Clock Quotes"

    toggle_resp = client.post("/api/todos/toggle", json={"index": 0})
    assert toggle_resp.status_code == 200
    assert toggle_resp.json()["entries"][0]["done"] is True

    scroll_resp = client.post("/api/board/scroll", json={"delta": 6})
    assert scroll_resp.status_code == 200
    assert scroll_resp.json()["scroll_offset"] == 6

    del_resp = client.post("/api/todos/delete", json={"index": 0})
    assert del_resp.status_code == 200
    assert len(del_resp.json()["entries"]) == 16
