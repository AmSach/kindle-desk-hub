"""FastAPI server for Kindle Desk Hub wireless display, Spotify lyrics, PDFs, and OPDS.

Serves both the browser Studio UI and lightweight Kindle endpoints on port 8787.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import httpx

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from kindle_desk_hub.config import AppSettings, detect_all_lan_ipv4s, detect_local_lan_ip
from kindle_desk_hub.e_ink_renderer import (
    RenderedFrame,
    render_hosted_image_frame,
    render_leaderboard_frame,
    render_placeholder_frame,
    render_spotify_lyrics_frame,
    render_table_clock_frame,
    select_clock_quote,
)
from kindle_desk_hub.kindle_push_client import push_png_to_kindle, set_kindle_frontlight
from kindle_desk_hub.leaderboard_engine import (
    LeaderboardService,
    add_todo_item,
    clamp_board_scroll_offset,
    delete_todo_item,
    toggle_todo_item,
    update_todo_item,
)
from kindle_desk_hub.pdf_engine import build_opds_catalog_xml, list_pdf_documents, render_pdf_page_frame
from kindle_desk_hub.spotify_lyrics import (
    SpotifyLyricsService,
    build_spotify_authorize_url,
    exchange_authorization_code,
    generate_pkce_pair,
)
from kindle_desk_hub.state_store import (
    DisplayMode,
    DisplayOrientation,
    RuntimeState,
    StateStore,
    default_startup_todos,
)

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
STATIC_DIR = Path(__file__).resolve().parent / "static"


class ModeUpdateRequest(BaseModel):
    """Request body for switching active Kindle display mode."""

    mode: DisplayMode


class OrientationUpdateRequest(BaseModel):
    """Request body for changing display orientation or 24-hour clock format."""

    orientation: DisplayOrientation | None = None
    clock_24h: bool | None = None


class PngSelectionRequest(BaseModel):
    """Request body for selecting or configuring hosted PNG display."""

    filename: str = ""
    slideshow_enabled: bool | None = None
    slideshow_seconds: int | None = Field(default=None, ge=5, le=3600)
    fit_mode: Literal["contain", "cover"] | None = None
    dither_enabled: bool | None = None


class PdfSelectionRequest(BaseModel):
    """Request body for selecting a PC PDF and stepping or jumping pages."""

    filename: str = ""
    page: int | None = Field(default=None, ge=0)
    delta: int | None = None
    contrast_boost: float | None = Field(default=None, ge=0.8, le=2.5)


class SpotifyConfigRequest(BaseModel):
    """Request body for updating Spotify OAuth, token, sp_dc cookie, or demo mode."""

    client_id: str | None = None
    client_secret: str | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    sp_dc_cookie: str | None = None
    demo_mode: bool | None = None


class LeaderboardConfigRequest(BaseModel):
    """Request body for updating To-Do / leaderboard data source or entries."""

    source: Literal["custom", "github", "json_url"] | None = None
    title: str | None = None
    subtitle: str | None = None
    github_query: str | None = None
    json_url: str | None = None
    entries: list[dict[str, object]] | None = None
    scroll_offset: int | None = Field(default=None, ge=0)


class BoardScrollRequest(BaseModel):
    """Request body for scrolling the Startup To-Do or leaderboard list on Kindle."""

    delta: int | None = None
    offset: int | None = Field(default=None, ge=0)


class TodoAddRequest(BaseModel):
    """Request body for adding a new Startup To-Do task."""

    name: str
    priority: str = "P1"
    subtitle: str = ""
    prepend: bool = True


class TodoIndexRequest(BaseModel):
    """Request body targeting one To-Do row by zero-based index."""

    index: int = Field(..., ge=0)


class TodoUpdateRequest(BaseModel):
    """Request body for editing an existing To-Do item's fields or completion."""

    index: int = Field(..., ge=0)
    name: str | None = None
    priority: str | None = None
    subtitle: str | None = None
    done: bool | None = None


class KindleTargetRequest(BaseModel):
    """Request body for updating Kindle push receiver IP/port or frontlight level."""

    kindle_ip: str | None = None
    kindle_port: int | None = Field(default=None, ge=1, le=65535)
    brightness_level: int | None = Field(default=None, ge=0, le=24)


def _probe_firewall_rule_cached(app_obj: FastAPI, port: int) -> bool:
    """Check cached Windows Firewall rule state for port 8787 without blocking UI polls."""
    now_epoch = time.time()
    last_check = float(getattr(app_obj.state, "fw_checked_at", 0.0) or 0.0)
    if (now_epoch - last_check) < 15.0:
        return bool(getattr(app_obj.state, "fw_open", True))

    rule_open = True
    try:
        output = subprocess.check_output(
            ["netsh", "advfirewall", "firewall", "show", "rule", f"name=Kindle Desk Hub Wireless Display ({port})"],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=2,
        )
        rule_open = "Enabled:" in output and "Yes" in output
    except Exception:
        rule_open = False

    app_obj.state.fw_checked_at = now_epoch
    app_obj.state.fw_open = rule_open
    return rule_open


def extract_client_ip(request: Request) -> str:
    """Resolve remote client IP from FastAPI request object."""
    if request.client and request.client.host:
        return str(request.client.host)
    return ""


def _read_arp_neighbors(lan_ip: str) -> list[str]:
    """Read local ARP cache neighbors excluding broadcast, multicast, and host IP."""
    neighbors: list[str] = []
    try:
        arp_output = subprocess.check_output(["arp", "-a"], text=True, timeout=3)
    except Exception:
        return neighbors

    for found_ip in re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", arp_output):
        if found_ip == lan_ip or found_ip.startswith(("127.", "224.", "239.", "255.")):
            continue
        if found_ip not in neighbors:
            neighbors.append(found_ip)
    return neighbors


async def discover_kindle_receiver_on_lan(port: int, lan_ip: str) -> str:
    """Probe ARP neighbors and the active /24 subnet for an open Kindle :8080 receiver."""
    # Step 1: Collect candidate IPv4 hosts from ARP cache plus the active /24 subnet.
    candidates = _read_arp_neighbors(lan_ip)
    ip_parts = lan_ip.split(".")
    if len(ip_parts) == 4:
        prefix = ".".join(ip_parts[:3])
        for octet in range(1, 255):
            candidate = f"{prefix}.{octet}"
            if candidate != lan_ip and candidate not in candidates:
                candidates.append(candidate)

    # Step 2: Concurrently probe /health on candidate hosts with a tight 220ms timeout.
    semaphore = asyncio.Semaphore(128)

    async def probe_host(client: httpx.AsyncClient, host_ip: str) -> str | None:
        async with semaphore:
            try:
                resp = await client.get(f"http://{host_ip}:{port}/health", timeout=0.22)
                return host_ip if (resp.status_code == 200 and "ok" in resp.text) else None
            except Exception:
                return None

    async with httpx.AsyncClient() as async_client:
        results = await asyncio.gather(*(probe_host(async_client, ip_addr) for ip_addr in candidates))

    for matched_ip in results:
        if matched_ip:
            return matched_ip
    return ""


def sanitize_filename(raw_name: str) -> str:
    """Strip directory traversal components and ensure a safe local filename."""
    safe_name = Path(raw_name).name.strip()
    if not safe_name or safe_name in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid filename.")
    return safe_name


def mask_secret_preview(raw_secret: str) -> str:
    """Return a masked secret summary without revealing credentials over HTTP."""
    cleaned = raw_secret.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "****"
    return f"{cleaned[:4]}...{cleaned[-4:]}"


def list_hosted_pngs(hosted_dir: Path) -> list[dict[str, object]]:
    """List sorted image files stored inside the hosted PNG folder."""
    items: list[dict[str, object]] = []
    if not hosted_dir.is_dir():
        return items
    for file_path in sorted(hosted_dir.iterdir(), key=lambda path_item: path_item.name.lower()):
        if file_path.is_file() and file_path.suffix.lower() in ALLOWED_IMAGE_EXTENSIONS:
            stat_info = file_path.stat()
            items.append(
                {
                    "filename": file_path.name,
                    "size_bytes": stat_info.st_size,
                    "url": f"/files/pngs/{quote(file_path.name)}",
                }
            )
    return items


class HubFrameCoordinator:
    """Coordinates active mode rendering and delta-hash evaluation across engines."""

    def __init__(
        self,
        settings: AppSettings,
        state_store: StateStore,
        spotify_service: SpotifyLyricsService,
        leaderboard_service: LeaderboardService,
    ) -> None:
        self._settings = settings
        self._state_store = state_store
        self._spotify_service = spotify_service
        self._leaderboard_service = leaderboard_service

    def render_active_frame(self) -> tuple[RenderedFrame, dict[str, object]]:
        """Render the 1072x1448 PNG matching the current mode and return rich status metadata."""
        runtime_state = self._state_store.snapshot()
        lan_url = f"http://{detect_local_lan_ip()}:{self._settings.port}"

        # Step 1: Dispatch cleanly via table lookup to keep nesting shallow.
        renderers = {
            "spotify": lambda: self._render_spotify_mode(runtime_state),
            "clock": lambda: self._render_clock_mode(runtime_state),
            "leaderboard": lambda: self._render_leaderboard_mode(runtime_state),
            "png": lambda: self._render_png_mode(runtime_state, lan_url),
            "pdf": lambda: self._render_pdf_mode(runtime_state, lan_url),
        }
        renderer_fn = renderers.get(runtime_state.active_mode, renderers["pdf"])
        frame, details = renderer_fn()

        # Step 2: Fold mode-switch/refresh nonce into the content hash so full flashes fire reliably.
        combined_hash = f"{frame.content_hash}-{runtime_state.force_full_refresh_nonce}"
        should_full_refresh = frame.full_refresh_recommended or (time.time() - runtime_state.mode_changed_epoch) < 4.0
        final_frame = RenderedFrame(
            png_bytes=frame.png_bytes,
            preview_png_bytes=frame.preview_png_bytes,
            content_hash=combined_hash,
            width=frame.width,
            height=frame.height,
            preview_width=frame.preview_width,
            preview_height=frame.preview_height,
            recommended_poll_ms=frame.recommended_poll_ms,
            full_refresh_recommended=should_full_refresh,
        )
        return final_frame, details

    def _render_spotify_mode(self, runtime_state: RuntimeState) -> tuple[RenderedFrame, dict[str, object]]:
        """Render live Spotify lyrics snapshot."""
        snapshot = self._spotify_service.get_live_snapshot()
        lyric_texts = [cue.text for cue in snapshot.cues]
        rendered = render_spotify_lyrics_frame(
            track_title=snapshot.track_title,
            artist_name=snapshot.artist_name,
            album_name=snapshot.album_name,
            progress_ms=snapshot.progress_ms,
            duration_ms=snapshot.duration_ms,
            is_playing=snapshot.is_playing,
            lyrics_source=snapshot.lyrics_source,
            lyric_lines=lyric_texts,
            active_line_index=snapshot.active_index,
            status_notice=snapshot.status_notice,
            screen_width=self._settings.screen_width,
            screen_height=self._settings.screen_height,
            orientation=runtime_state.display_orientation,
            clock_24h=runtime_state.clock_24h,
            cover_image_bytes=snapshot.cover_image_bytes,
            track_extra_meta=snapshot.track_meta_line,
        )
        details = {
            "track_title": snapshot.track_title,
            "artist_name": snapshot.artist_name,
            "lyrics_source": snapshot.lyrics_source,
            "active_index": snapshot.active_index,
            "is_playing": snapshot.is_playing,
        }
        return rendered, details

    def _render_clock_mode(self, runtime_state: RuntimeState) -> tuple[RenderedFrame, dict[str, object]]:
        """Render standalone desk table clock with optional live track ticker."""
        now_playing_text = ""
        if (
            runtime_state.spotify_access_token
            or runtime_state.spotify_refresh_token
            or runtime_state.spotify_sp_dc_cookie
            or runtime_state.spotify_demo_mode
        ):
            snapshot = self._spotify_service.get_live_snapshot()
            if snapshot.is_playing and snapshot.track_title:
                now_playing_text = f"Playing: {snapshot.track_title} - {snapshot.artist_name}"
        rendered = render_table_clock_frame(
            now_playing_summary=now_playing_text,
            screen_width=self._settings.screen_width,
            screen_height=self._settings.screen_height,
            orientation=runtime_state.display_orientation,
            clock_24h=runtime_state.clock_24h,
        )
        from datetime import datetime

        quote_text, quote_author = select_clock_quote(datetime.now())
        return rendered, {
            "clock_24h": runtime_state.clock_24h,
            "ticker": now_playing_text,
            "quote": quote_text,
            "quote_author": quote_author,
        }

    def _render_leaderboard_mode(self, runtime_state: RuntimeState) -> tuple[RenderedFrame, dict[str, object]]:
        """Render scrollable Startup To-Do or leaderboard snapshot."""
        board = self._leaderboard_service.get_snapshot()
        visible_cap = 8 if runtime_state.display_orientation != "portrait" else 10
        clamped_offset = clamp_board_scroll_offset(
            total_entries=len(board.entries),
            scroll_offset=runtime_state.board_scroll_offset,
            visible_rows=visible_cap,
        )
        rendered = render_leaderboard_frame(
            title=board.title,
            subtitle=board.subtitle,
            source_label=board.source_label,
            entries=board.entries,
            updated_label=board.updated_label,
            screen_width=self._settings.screen_width,
            screen_height=self._settings.screen_height,
            orientation=runtime_state.display_orientation,
            scroll_offset=clamped_offset,
        )
        details = {
            "title": board.title,
            "source": board.source_label,
            "entry_count": len(board.entries),
            "scroll_offset": clamped_offset,
        }
        return rendered, details

    def _render_png_mode(self, runtime_state: RuntimeState, lan_url: str) -> tuple[RenderedFrame, dict[str, object]]:
        """Render active or slideshow-selected hosted PNG/image."""
        available_images = list_hosted_pngs(self._settings.hosted_pngs_dir)
        if not available_images:
            placeholder = render_placeholder_frame(
                mode_name="Hosted PNGs",
                headline="No Images Uploaded Yet",
                instruction_text="Drop any PNG, JPG, or WebP into the Kindle Desk Hub Studio or POST to /api/pngs/upload.",
                server_url=lan_url,
                screen_width=self._settings.screen_width,
                screen_height=self._settings.screen_height,
                orientation=runtime_state.display_orientation,
            )
            return placeholder, {"filename": "", "count": 0}

        filenames = [str(item["filename"]) for item in available_images]
        if runtime_state.png_slideshow_enabled and len(filenames) > 1:
            slide_slot = int(time.time() // max(5, runtime_state.png_slideshow_seconds)) % len(filenames)
            chosen_name = filenames[slide_slot]
        elif runtime_state.active_png_filename in filenames:
            chosen_name = runtime_state.active_png_filename
        else:
            chosen_name = filenames[0]

        target_path = self._settings.hosted_pngs_dir / chosen_name
        rendered = render_hosted_image_frame(
            image_path=target_path,
            fit_mode=runtime_state.png_fit_mode,
            dither_enabled=runtime_state.png_dither_enabled,
            screen_width=self._settings.screen_width,
            screen_height=self._settings.screen_height,
            orientation=runtime_state.display_orientation,
        )
        return rendered, {"filename": chosen_name, "count": len(filenames)}

    def _render_pdf_mode(self, runtime_state: RuntimeState, lan_url: str) -> tuple[RenderedFrame, dict[str, object]]:
        """Render the active PDF page from the PC PDF library."""
        available_pdfs = list_pdf_documents(self._settings.pdfs_dir)
        if not available_pdfs:
            placeholder = render_placeholder_frame(
                mode_name="PC PDF Streamer",
                headline="No PDFs Loaded Yet",
                instruction_text="Upload a PDF in the Studio to stream pages live, or point KOReader OPDS to /opds for full wireless downloads.",
                server_url=f"{lan_url}/opds",
                screen_width=self._settings.screen_width,
                screen_height=self._settings.screen_height,
                orientation=runtime_state.display_orientation,
            )
            return placeholder, {"filename": "", "page": 0, "total_pages": 0}

        pdf_names = [doc.filename for doc in available_pdfs]
        chosen_name = runtime_state.active_pdf_filename if runtime_state.active_pdf_filename in pdf_names else pdf_names[0]
        target_path = self._settings.pdfs_dir / chosen_name
        rendered, clamped_page, total_pages = render_pdf_page_frame(
            pdf_path=target_path,
            page_index=runtime_state.active_pdf_page,
            contrast_boost=runtime_state.pdf_contrast_boost,
            screen_width=self._settings.screen_width,
            screen_height=self._settings.screen_height,
            orientation=runtime_state.display_orientation,
        )
        return rendered, {"filename": chosen_name, "page": clamped_page, "total_pages": total_pages}


def create_app(
    settings: AppSettings | None = None,
    spotify_service: SpotifyLyricsService | None = None,
    leaderboard_service: LeaderboardService | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or AppSettings.from_root()
    state_store = StateStore(resolved_settings)
    resolved_spotify = spotify_service or SpotifyLyricsService(state_store=state_store, cache_dir=resolved_settings.cache_dir)
    resolved_leaderboard = leaderboard_service or LeaderboardService(settings=resolved_settings, state_store=state_store)
    coordinator = HubFrameCoordinator(
        settings=resolved_settings,
        state_store=state_store,
        spotify_service=resolved_spotify,
        leaderboard_service=resolved_leaderboard,
    )

    app = FastAPI(title="Kindle Desk Hub", version="0.1.0")
    app.state.settings = resolved_settings
    app.state.state_store = state_store
    app.state.spotify_service = resolved_spotify
    app.state.leaderboard_service = resolved_leaderboard
    app.state.coordinator = coordinator

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def serve_studio_index() -> HTMLResponse:
        """Serve the Kindle Desk Hub browser studio page."""
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            return HTMLResponse("<h1>Kindle Desk Hub Running</h1>", status_code=200)
        return HTMLResponse(index_path.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health_check() -> dict[str, str]:
        """Lightweight liveness probe."""
        return {"status": "ok", "device": "kindle_pw3_5_16_2_1_1"}

    @app.get("/api/status")
    def get_hub_status(request: Request) -> dict[str, object]:
        """Return complete Studio UI state without exposing raw secret strings."""
        runtime_state = state_store.snapshot()
        lan_ip = detect_local_lan_ip()
        base_url = f"http://{lan_ip}:{resolved_settings.port}"
        all_lan_urls = [f"http://{ip_addr}:{resolved_settings.port}" for ip_addr in detect_all_lan_ipv4s()]
        _, frame_details = coordinator.render_active_frame()
        poll_age_seconds = (
            round(time.time() - runtime_state.last_kindle_poll_epoch, 1)
            if runtime_state.last_kindle_poll_epoch > 0
            else None
        )
        return {
            "active_mode": runtime_state.active_mode,
            "display_orientation": runtime_state.display_orientation,
            "clock_24h": runtime_state.clock_24h,
            "lan_ip": lan_ip,
            "all_lan_urls": all_lan_urls,
            "server_port": resolved_settings.port,
            "base_url": base_url,
            "opds_url": f"{base_url}/opds",
            "frame_url": f"{base_url}/api/kindle/frame.png",
            "kindle_last_poll_age_s": poll_age_seconds,
            "kindle_connected": poll_age_seconds is not None and poll_age_seconds < 30.0,
            "kindle_last_endpoint": runtime_state.last_kindle_endpoint,
            "kindle_last_user_agent": runtime_state.last_kindle_user_agent,
            "firewall_port_open": _probe_firewall_rule_cached(app, resolved_settings.port),
            "kindle_device_ip": runtime_state.kindle_device_ip,
            "kindle_push_port": runtime_state.kindle_push_port,
            "frame_details": frame_details,
            "png_state": {
                "active_filename": runtime_state.active_png_filename,
                "slideshow_enabled": runtime_state.png_slideshow_enabled,
                "slideshow_seconds": runtime_state.png_slideshow_seconds,
                "fit_mode": runtime_state.png_fit_mode,
                "dither_enabled": runtime_state.png_dither_enabled,
                "files": list_hosted_pngs(resolved_settings.hosted_pngs_dir),
            },
            "pdf_state": {
                "active_filename": runtime_state.active_pdf_filename,
                "active_page": runtime_state.active_pdf_page,
                "contrast_boost": runtime_state.pdf_contrast_boost,
                "files": [doc.__dict__ for doc in list_pdf_documents(resolved_settings.pdfs_dir)],
            },
            "spotify_state": {
                "demo_mode": runtime_state.spotify_demo_mode,
                "has_client_id": bool(runtime_state.spotify_client_id),
                "has_client_secret": bool(runtime_state.spotify_client_secret),
                "has_access_token": bool(runtime_state.spotify_access_token),
                "has_refresh_token": bool(runtime_state.spotify_refresh_token),
                "has_sp_dc_cookie": bool(runtime_state.spotify_sp_dc_cookie),
                "client_id_preview": mask_secret_preview(runtime_state.spotify_client_id),
                "redirect_uri": resolved_settings.spotify_redirect_uri,
            },
            "leaderboard_state": {
                "source": runtime_state.leaderboard_source,
                "title": runtime_state.leaderboard_title,
                "subtitle": runtime_state.leaderboard_subtitle,
                "github_query": runtime_state.leaderboard_github_query,
                "json_url": runtime_state.leaderboard_json_url,
                "entries": runtime_state.leaderboard_entries,
                "scroll_offset": runtime_state.board_scroll_offset,
            },
            "request_host": str(request.base_url).rstrip("/"),
        }

    @app.post("/api/mode")
    def update_active_mode(body: ModeUpdateRequest) -> dict[str, object]:
        """Switch active display mode and trigger an e-ink full refresh."""
        updated = state_store.update(active_mode=body.mode)
        return {"active_mode": updated.active_mode, "nonce": updated.force_full_refresh_nonce}

    @app.post("/api/orientation")
    def update_orientation(body: OrientationUpdateRequest) -> dict[str, object]:
        """Switch portrait/landscape orientation or 24-hour clock format."""
        updates: dict[str, object] = {}
        if body.orientation is not None:
            updates["display_orientation"] = body.orientation
        if body.clock_24h is not None:
            updates["clock_24h"] = body.clock_24h
        updated = state_store.update(**updates)
        state_store.request_full_refresh()
        return {
            "display_orientation": updated.display_orientation,
            "clock_24h": updated.clock_24h,
            "nonce": updated.force_full_refresh_nonce,
        }

    @app.post("/api/orientation/toggle")
    def toggle_orientation() -> dict[str, object]:
        """Cycle between portrait and landscape_right cleanly from a 1-tap Kindle button."""
        current = state_store.snapshot().display_orientation
        next_orient: DisplayOrientation = "landscape_right" if current == "portrait" else "portrait"
        updated = state_store.update(display_orientation=next_orient)
        state_store.request_full_refresh()
        return {"display_orientation": updated.display_orientation, "nonce": updated.force_full_refresh_nonce}

    @app.post("/api/kindle/refresh")
    def trigger_full_refresh() -> dict[str, int]:
        """Force the next Kindle poll to run a full ghosting-clearing e-ink flash."""
        nonce = state_store.request_full_refresh()
        return {"nonce": nonce}

    @app.get("/api/kindle/meta")
    def get_kindle_frame_metadata() -> dict[str, object]:
        """JSON metadata consumed by monitoring tools and Studio browser preview."""
        rendered_frame, details = coordinator.render_active_frame()
        runtime_state = state_store.snapshot()
        return {
            "mode": runtime_state.active_mode,
            "orientation": runtime_state.display_orientation,
            "hash": rendered_frame.content_hash,
            "poll_ms": rendered_frame.recommended_poll_ms,
            "full_refresh": 1 if rendered_frame.full_refresh_recommended else 0,
            "width": rendered_frame.width,
            "height": rendered_frame.height,
            "preview_width": rendered_frame.preview_width,
            "preview_height": rendered_frame.preview_height,
            "details": details,
        }

    @app.get("/api/kindle/meta.txt", response_class=PlainTextResponse)
    def get_kindle_frame_metadata_text(request: Request) -> PlainTextResponse:
        """Pipe-delimited metadata endpoint polled by Desk OS and Kindle shell clients."""
        state_store.record_kindle_poll(
            request.headers.get("user-agent", "kindle-shell"),
            client_ip=extract_client_ip(request),
            endpoint="/api/kindle/meta.txt",
        )
        rendered_frame, _ = coordinator.render_active_frame()
        runtime_state = state_store.snapshot()
        flag_int = 1 if rendered_frame.full_refresh_recommended else 0
        line_payload = f"{runtime_state.active_mode}|{rendered_frame.content_hash}|{rendered_frame.recommended_poll_ms}|{flag_int}\n"
        return PlainTextResponse(content=line_payload, headers={"Cache-Control": "no-store"})

    @app.get("/api/kindle/frame.png")
    def get_kindle_frame_png(request: Request) -> Response:
        """Return the 1072x1448 grayscale PNG rendered for the Kindle PW3 framebuffer."""
        state_store.record_kindle_poll(
            request.headers.get("user-agent", "kindle-frame"),
            client_ip=extract_client_ip(request),
            endpoint="/api/kindle/frame.png",
        )
        rendered_frame, _ = coordinator.render_active_frame()
        return Response(
            content=rendered_frame.png_bytes,
            media_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Hash": rendered_frame.content_hash,
                "X-Full-Refresh": "1" if rendered_frame.full_refresh_recommended else "0",
            },
        )

    @app.get("/api/kindle/preview.png")
    def get_studio_upright_preview_png(request: Request) -> Response:
        """Return upright preview PNG (unrotated in landscape) for Studio and Desk OS."""
        client_ip = extract_client_ip(request)
        if client_ip and client_ip not in ("127.0.0.1", "::1", "localhost"):
            state_store.record_kindle_poll(
                request.headers.get("user-agent", "kindle-desk-os"),
                client_ip=client_ip,
                endpoint="/api/kindle/preview.png",
            )
        rendered_frame, _ = coordinator.render_active_frame()
        return Response(
            content=rendered_frame.preview_png_bytes,
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/kindle/client/{script_name}", response_class=PlainTextResponse)
    def serve_kindle_client_script(script_name: str, request: Request) -> PlainTextResponse:
        """Serve Kindle client Lua/shell files over Wi-Fi so updates avoid slow USB Drive Mode."""
        state_store.record_kindle_poll(
            request.headers.get("user-agent", "kindle-ota"),
            client_ip=extract_client_ip(request),
            endpoint=f"/api/kindle/client/{script_name}",
        )
        safe_name = sanitize_filename(script_name)
        allowed_scripts = {
            "desk_os.lua",
            "desk_os_launcher.sh",
            "desk_hub_touch.lua",
            "desk_hub_standalone.lua",
            "desk_hub_pull.sh",
            "quotes_bank.json",
        }
        if safe_name not in allowed_scripts:
            raise HTTPException(status_code=404, detail="Client script not found.")
        script_path = resolved_settings.project_root / "kindle_client" / safe_name
        if safe_name == "quotes_bank.json":
            script_path = Path(__file__).resolve().parent / "quotes_bank.json"
        if not script_path.is_file():
            raise HTTPException(status_code=404, detail="Client script missing on disk.")
        lf_text = script_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        return PlainTextResponse(content=lf_text, headers={"Cache-Control": "no-store"})

    @app.post("/api/pngs/upload")
    async def upload_hosted_png(
        file: UploadFile = File(...),
        activate: bool = Query(default=True),
    ) -> dict[str, object]:
        """Upload a PNG/JPG/WebP file to host on the wireless display."""
        safe_name = sanitize_filename(file.filename or "upload.png")
        suffix = Path(safe_name).suffix.lower()
        if suffix not in ALLOWED_IMAGE_EXTENSIONS:
            raise HTTPException(status_code=400, detail="Unsupported image file extension.")

        payload = await file.read()
        if not payload:
            raise HTTPException(status_code=400, detail="Uploaded image file is empty.")

        destination = resolved_settings.hosted_pngs_dir / safe_name
        destination.write_bytes(payload)
        if activate:
            state_store.update(active_png_filename=safe_name, active_mode="png")
            state_store.request_full_refresh()
        return {"filename": safe_name, "size_bytes": len(payload), "activated": activate}

    @app.post("/api/pngs/select")
    def select_hosted_png(body: PngSelectionRequest) -> dict[str, object]:
        """Configure hosted PNG display options and optionally switch to PNG mode."""
        updates: dict[str, object] = {}
        if body.filename:
            safe_name = sanitize_filename(body.filename)
            if not (resolved_settings.hosted_pngs_dir / safe_name).is_file():
                raise HTTPException(status_code=404, detail="Hosted image not found.")
            updates["active_png_filename"] = safe_name
            updates["active_mode"] = "png"
        if body.slideshow_enabled is not None:
            updates["png_slideshow_enabled"] = body.slideshow_enabled
        if body.slideshow_seconds is not None:
            updates["png_slideshow_seconds"] = body.slideshow_seconds
        if body.fit_mode is not None:
            updates["png_fit_mode"] = body.fit_mode
        if body.dither_enabled is not None:
            updates["png_dither_enabled"] = body.dither_enabled

        updated = state_store.update(**updates)
        state_store.request_full_refresh()
        return {"active_png_filename": updated.active_png_filename, "active_mode": updated.active_mode}

    @app.delete("/api/pngs/{filename}")
    def delete_hosted_png(filename: str) -> dict[str, str]:
        """Remove a hosted PNG file from disk."""
        safe_name = sanitize_filename(filename)
        target = resolved_settings.hosted_pngs_dir / safe_name
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Image not found.")
        target.unlink()
        if state_store.snapshot().active_png_filename == safe_name:
            state_store.update(active_png_filename="")
        return {"deleted": safe_name}

    @app.get("/files/pngs/{filename}")
    def serve_hosted_png(filename: str) -> FileResponse:
        """Serve raw hosted image file."""
        safe_name = sanitize_filename(filename)
        target = resolved_settings.hosted_pngs_dir / safe_name
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Image not found.")
        return FileResponse(path=str(target))

    @app.post("/api/pdfs/upload")
    async def upload_pdf_document(
        file: UploadFile = File(...),
        activate: bool = Query(default=True),
    ) -> dict[str, object]:
        """Upload a PDF from the user's PC for wireless page streaming & KOReader OPDS."""
        safe_name = sanitize_filename(file.filename or "document.pdf")
        if Path(safe_name).suffix.lower() != ".pdf":
            raise HTTPException(status_code=400, detail="Only .pdf files are supported.")

        payload = await file.read()
        if not payload:
            raise HTTPException(status_code=400, detail="Uploaded PDF file is empty.")

        destination = resolved_settings.pdfs_dir / safe_name
        destination.write_bytes(payload)
        if activate:
            state_store.update(active_pdf_filename=safe_name, active_pdf_page=0, active_mode="pdf")
            state_store.request_full_refresh()
        return {"filename": safe_name, "size_bytes": len(payload), "activated": activate}

    @app.post("/api/pdfs/select")
    def select_or_step_pdf(body: PdfSelectionRequest) -> dict[str, object]:
        """Select active PDF document and step or jump its page cursor."""
        runtime_state = state_store.snapshot()
        available = list_pdf_documents(resolved_settings.pdfs_dir)
        pdf_map = {doc.filename: doc for doc in available}

        chosen_name = sanitize_filename(body.filename) if body.filename else runtime_state.active_pdf_filename
        if not chosen_name and available:
            chosen_name = available[0].filename
        if not chosen_name or chosen_name not in pdf_map:
            raise HTTPException(status_code=404, detail="PDF document not found.")

        total_pages = max(1, pdf_map[chosen_name].page_count)
        if body.page is not None:
            next_page = body.page
        elif body.delta is not None:
            base_page = 0 if body.filename and body.filename != runtime_state.active_pdf_filename else runtime_state.active_pdf_page
            next_page = base_page + body.delta
        else:
            next_page = 0 if chosen_name != runtime_state.active_pdf_filename else runtime_state.active_pdf_page

        clamped_page = min(max(0, next_page), total_pages - 1)
        updates: dict[str, object] = {
            "active_pdf_filename": chosen_name,
            "active_pdf_page": clamped_page,
            "active_mode": "pdf",
        }
        if body.contrast_boost is not None:
            updates["pdf_contrast_boost"] = body.contrast_boost

        state_store.update(**updates)
        state_store.request_full_refresh()
        return {"filename": chosen_name, "page": clamped_page, "total_pages": total_pages}

    @app.delete("/api/pdfs/{filename}")
    def delete_pdf_document(filename: str) -> dict[str, str]:
        """Delete a PDF from the local library."""
        safe_name = sanitize_filename(filename)
        target = resolved_settings.pdfs_dir / safe_name
        if not target.is_file():
            raise HTTPException(status_code=404, detail="PDF not found.")
        target.unlink()
        if state_store.snapshot().active_pdf_filename == safe_name:
            state_store.update(active_pdf_filename="", active_pdf_page=0)
        return {"deleted": safe_name}

    @app.get("/files/pdfs/{filename}")
    def download_pdf_document(filename: str) -> FileResponse:
        """Serve raw PDF file for KOReader OPDS downloads."""
        safe_name = sanitize_filename(filename)
        target = resolved_settings.pdfs_dir / safe_name
        if not target.is_file():
            raise HTTPException(status_code=404, detail="PDF not found.")
        return FileResponse(path=str(target), media_type="application/pdf", filename=safe_name)

    @app.get("/opds")
    def serve_opds_catalog(request: Request) -> Response:
        """Serve Atom OPDS 1.2 XML feed consumable by KOReader Wireless Catalog."""
        base_url = str(request.base_url).rstrip("/")
        docs = list_pdf_documents(resolved_settings.pdfs_dir)
        xml_body = build_opds_catalog_xml(base_url=base_url, pdf_documents=docs)
        return Response(
            content=xml_body,
            media_type="application/atom+xml;profile=opds-catalog;kind=acquisition;charset=utf-8",
        )

    @app.post("/api/spotify/config")
    def update_spotify_config(body: SpotifyConfigRequest) -> dict[str, object]:
        """Update Spotify credentials, tokens, sp_dc cookie, or demo toggle."""
        updates: dict[str, object] = {}
        if body.client_id is not None:
            updates["spotify_client_id"] = body.client_id.strip()
        if body.client_secret is not None:
            updates["spotify_client_secret"] = body.client_secret.strip()
        if body.access_token is not None:
            updates["spotify_access_token"] = body.access_token.strip()
            updates["spotify_token_expires_at"] = 0.0
        if body.refresh_token is not None:
            updates["spotify_refresh_token"] = body.refresh_token.strip()
        if body.sp_dc_cookie is not None:
            updates["spotify_sp_dc_cookie"] = body.sp_dc_cookie.strip()
        if body.demo_mode is not None:
            updates["spotify_demo_mode"] = body.demo_mode

        updated = state_store.update(**updates)
        state_store.request_full_refresh()
        return {
            "demo_mode": updated.spotify_demo_mode,
            "has_access_token": bool(updated.spotify_access_token),
            "has_refresh_token": bool(updated.spotify_refresh_token),
            "has_sp_dc_cookie": bool(updated.spotify_sp_dc_cookie),
        }

    @app.get("/api/spotify/login")
    def start_spotify_oauth() -> RedirectResponse:
        """Redirect browser to Spotify OAuth authorization screen (supports PKCE without secret)."""
        runtime_state = state_store.snapshot()
        if not runtime_state.spotify_client_id:
            raise HTTPException(status_code=400, detail="Set Spotify Client ID first before connecting.")
        code_challenge = ""
        if not runtime_state.spotify_client_secret:
            verifier, challenge = generate_pkce_pair()
            app.state.pkce_verifier = verifier
            code_challenge = challenge
        else:
            app.state.pkce_verifier = ""
        auth_url = build_spotify_authorize_url(
            client_id=runtime_state.spotify_client_id,
            redirect_uri=resolved_settings.spotify_redirect_uri,
            code_challenge=code_challenge,
        )
        return RedirectResponse(url=auth_url)

    @app.get("/api/spotify/callback")
    def handle_spotify_oauth_callback(code: str = "", error: str = "") -> RedirectResponse:
        """Handle Spotify OAuth redirect (confidential or PKCE) and persist tokens."""
        if error or not code:
            raise HTTPException(status_code=400, detail=f"Spotify OAuth failed: {error or 'missing code'}")

        runtime_state = state_store.snapshot()
        pkce_verifier = str(getattr(app.state, "pkce_verifier", "") or "")
        if not runtime_state.spotify_client_id:
            raise HTTPException(status_code=400, detail="Spotify Client ID is required.")
        if not runtime_state.spotify_client_secret and not pkce_verifier:
            raise HTTPException(status_code=400, detail="Spotify Client Secret or active PKCE session is required.")

        token_payload = exchange_authorization_code(
            code=code,
            client_id=runtime_state.spotify_client_id,
            client_secret=runtime_state.spotify_client_secret,
            redirect_uri=resolved_settings.spotify_redirect_uri,
            code_verifier=pkce_verifier,
        )
        access_token = str(token_payload.get("access_token", ""))
        refresh_token = str(token_payload.get("refresh_token", runtime_state.spotify_refresh_token))
        expires_in = int(token_payload.get("expires_in", 3600))
        state_store.update(
            spotify_access_token=access_token,
            spotify_refresh_token=refresh_token,
            spotify_token_expires_at=time.time() + expires_in,
            spotify_demo_mode=False,
        )
        state_store.request_full_refresh()
        return RedirectResponse(url="/?spotify=connected")

    @app.get("/api/spotify/kindle-auth")
    def download_kindle_spotify_auth() -> Response:
        """Download spotify_auth.json ready to drop into /mnt/us/desk_hub/ for standalone Kindle Wi-Fi."""
        import json as json_mod

        runtime_state = state_store.snapshot()
        sp_web_token = ""
        sp_client_token = ""
        sp_web_exp = 0
        if runtime_state.spotify_sp_dc_cookie:
            try:
                sp_web_token, sp_client_token = resolved_spotify._ensure_sp_dc_web_tokens(runtime_state.spotify_sp_dc_cookie)
                sp_web_exp = int(resolved_spotify._web_token_expires_at or 0)
            except Exception:
                sp_web_token, sp_client_token, sp_web_exp = "", "", 0

        auth_payload = {
            "client_id": runtime_state.spotify_client_id,
            "client_secret": runtime_state.spotify_client_secret,
            "access_token": runtime_state.spotify_access_token,
            "refresh_token": runtime_state.spotify_refresh_token,
            "expires_at": int(runtime_state.spotify_token_expires_at or 0),
            "sp_dc": runtime_state.spotify_sp_dc_cookie,
            "sp_web_token": sp_web_token,
            "sp_client_token": sp_client_token,
            "sp_web_exp": sp_web_exp,
        }
        return Response(
            content=json_mod.dumps(auth_payload, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="spotify_auth.json"'},
        )

    @app.get("/api/spotify/now-playing")
    def get_spotify_now_playing() -> dict[str, object]:
        """Return live Spotify playback and synced lyric cues for Studio UI."""
        snapshot = resolved_spotify.get_live_snapshot()
        return {
            "track_id": snapshot.track_id,
            "track_title": snapshot.track_title,
            "artist_name": snapshot.artist_name,
            "album_name": snapshot.album_name,
            "progress_ms": snapshot.progress_ms,
            "duration_ms": snapshot.duration_ms,
            "is_playing": snapshot.is_playing,
            "lyrics_source": snapshot.lyrics_source,
            "active_index": snapshot.active_index,
            "status_notice": snapshot.status_notice,
            "cues": [{"start_ms": cue.start_ms, "text": cue.text} for cue in snapshot.cues],
        }

    @app.get("/api/leaderboard")
    def get_leaderboard_data() -> dict[str, object]:
        """Return active Startup To-Do or leaderboard rows with scroll offset metadata."""
        runtime_state = state_store.snapshot()
        board = resolved_leaderboard.get_snapshot()
        return {
            "title": board.title,
            "subtitle": board.subtitle,
            "source_label": board.source_label,
            "updated_label": board.updated_label,
            "entries": board.entries,
            "scroll_offset": runtime_state.board_scroll_offset,
            "total_entries": len(board.entries),
        }

    @app.post("/api/leaderboard/config")
    def update_leaderboard_config(body: LeaderboardConfigRequest) -> dict[str, object]:
        """Update To-Do / leaderboard source, title, query, custom rows, or scroll offset."""
        updates: dict[str, object] = {}
        if body.source is not None:
            updates["leaderboard_source"] = body.source
        if body.title is not None:
            updates["leaderboard_title"] = body.title.strip()
        if body.subtitle is not None:
            updates["leaderboard_subtitle"] = body.subtitle.strip()
        if body.github_query is not None:
            updates["leaderboard_github_query"] = body.github_query.strip()
        if body.json_url is not None:
            updates["leaderboard_json_url"] = body.json_url.strip()
        if body.entries is not None:
            updates["leaderboard_entries"] = body.entries
            updates["board_scroll_offset"] = clamp_board_scroll_offset(
                total_entries=len(body.entries),
                scroll_offset=state_store.snapshot().board_scroll_offset if body.scroll_offset is None else body.scroll_offset,
            )
        elif body.scroll_offset is not None:
            updates["board_scroll_offset"] = body.scroll_offset

        updated = state_store.update(**updates)
        resolved_leaderboard.invalidate_cache()
        state_store.request_full_refresh()
        return {
            "source": updated.leaderboard_source,
            "title": updated.leaderboard_title,
            "scroll_offset": updated.board_scroll_offset,
        }

    @app.post("/api/board/scroll")
    def scroll_board_list(body: BoardScrollRequest) -> dict[str, object]:
        """Scroll Startup To-Do or leaderboard window across all items cleanly."""
        runtime_state = state_store.snapshot()
        board = resolved_leaderboard.get_snapshot()
        visible_cap = 8 if runtime_state.display_orientation != "portrait" else 10
        target_offset = body.offset if body.offset is not None else runtime_state.board_scroll_offset + (body.delta or 0)
        clamped = clamp_board_scroll_offset(
            total_entries=len(board.entries),
            scroll_offset=target_offset,
            visible_rows=visible_cap,
        )
        updated = state_store.update(board_scroll_offset=clamped)
        state_store.request_full_refresh()
        return {
            "scroll_offset": updated.board_scroll_offset,
            "total_entries": len(board.entries),
            "visible_capacity": visible_cap,
        }

    @app.post("/api/todos/add")
    def add_startup_todo(body: TodoAddRequest) -> dict[str, object]:
        """Add a new Startup To-Do item and refresh Kindle frame."""
        runtime_state = state_store.snapshot()
        next_entries = add_todo_item(
            entries=runtime_state.leaderboard_entries,
            name=body.name,
            priority=body.priority,
            subtitle=body.subtitle,
            prepend=body.prepend,
        )
        updated = state_store.update(
            leaderboard_source="custom",
            leaderboard_entries=next_entries,
            board_scroll_offset=0 if body.prepend else runtime_state.board_scroll_offset,
        )
        state_store.request_full_refresh()
        return {"entries": updated.leaderboard_entries, "scroll_offset": updated.board_scroll_offset}

    @app.post("/api/todos/toggle")
    def toggle_startup_todo(body: TodoIndexRequest) -> dict[str, object]:
        """Toggle done/open status of one Startup To-Do item by zero-based index."""
        runtime_state = state_store.snapshot()
        next_entries = toggle_todo_item(runtime_state.leaderboard_entries, body.index)
        updated = state_store.update(leaderboard_source="custom", leaderboard_entries=next_entries)
        state_store.request_full_refresh()
        return {"entries": updated.leaderboard_entries}

    @app.post("/api/todos/update")
    def update_startup_todo_route(body: TodoUpdateRequest) -> dict[str, object]:
        """Edit title, priority, detail, or completion state of one To-Do row."""
        runtime_state = state_store.snapshot()
        next_entries = update_todo_item(
            entries=runtime_state.leaderboard_entries,
            item_index=body.index,
            name=body.name,
            priority=body.priority,
            subtitle=body.subtitle,
            done=body.done,
        )
        updated = state_store.update(leaderboard_source="custom", leaderboard_entries=next_entries)
        state_store.request_full_refresh()
        return {"entries": updated.leaderboard_entries}

    @app.post("/api/todos/delete")
    def delete_startup_todo(body: TodoIndexRequest) -> dict[str, object]:
        """Delete one Startup To-Do item and clamp scroll offset safely."""
        runtime_state = state_store.snapshot()
        next_entries = delete_todo_item(runtime_state.leaderboard_entries, body.index)
        clamped = clamp_board_scroll_offset(len(next_entries), runtime_state.board_scroll_offset)
        updated = state_store.update(
            leaderboard_source="custom",
            leaderboard_entries=next_entries,
            board_scroll_offset=clamped,
        )
        state_store.request_full_refresh()
        return {"entries": updated.leaderboard_entries, "scroll_offset": updated.board_scroll_offset}

    @app.post("/api/todos/reset")
    def reset_startup_todos() -> dict[str, object]:
        """Restore the default Startup To-Do list cleanly."""
        updated = state_store.update(
            leaderboard_source="custom",
            leaderboard_title="Startup To-Do",
            leaderboard_subtitle="Edit desk_hub/todo.txt on USB or manage here",
            leaderboard_entries=default_startup_todos(),
            board_scroll_offset=0,
        )
        state_store.request_full_refresh()
        return {"entries": updated.leaderboard_entries, "scroll_offset": 0}

    @app.post("/api/kindle/target")
    def update_kindle_target(body: KindleTargetRequest) -> dict[str, object]:
        """Save Kindle direct-push IP/port and optionally update frontlight."""
        updates: dict[str, object] = {}
        if body.kindle_ip is not None:
            updates["kindle_device_ip"] = body.kindle_ip.strip()
        if body.kindle_port is not None:
            updates["kindle_push_port"] = body.kindle_port
        updated = state_store.update(**updates)

        brightness_msg = ""
        if body.brightness_level is not None and updated.kindle_device_ip:
            result = set_kindle_frontlight(
                kindle_ip=updated.kindle_device_ip,
                kindle_port=updated.kindle_push_port,
                level=body.brightness_level,
            )
            brightness_msg = result.message

        return {
            "kindle_ip": updated.kindle_device_ip,
            "kindle_port": updated.kindle_push_port,
            "brightness_message": brightness_msg,
        }

    @app.post("/api/kindle/register")
    def register_kindle_receiver(request: Request, port: int = Query(default=8080, ge=1, le=65535), ip: str = Query(default="")) -> dict[str, object]:
        """Auto-register the Kindle's Wi-Fi IP and port when launched on the device."""
        detected_ip = ip.strip() or extract_client_ip(request)
        if detected_ip in ("127.0.0.1", "::1", "localhost"):
            detected_ip = ""
        updated = state_store.update(
            kindle_device_ip=detected_ip or state_store.snapshot().kindle_device_ip,
            kindle_push_port=port,
        )
        state_store.record_kindle_poll(
            user_agent=request.headers.get("user-agent", ""),
            client_ip=detected_ip,
            endpoint="/api/kindle/register",
        )
        return {"kindle_ip": updated.kindle_device_ip, "kindle_port": updated.kindle_push_port}

    @app.post("/api/kindle/discover")
    async def auto_discover_kindle() -> dict[str, object]:
        """Scan local LAN subnet for a running Kindle Wireless Receiver on port 8080."""
        runtime_state = state_store.snapshot()
        lan_ip = detect_local_lan_ip()
        found_ip = await discover_kindle_receiver_on_lan(port=runtime_state.kindle_push_port, lan_ip=lan_ip)
        if found_ip:
            state_store.update(kindle_device_ip=found_ip)
            return {"found": True, "kindle_ip": found_ip, "message": f"Found Kindle receiver at {found_ip}:{runtime_state.kindle_push_port}"}
        return {
            "found": False,
            "kindle_ip": runtime_state.kindle_device_ip,
            "message": "No open :8080 receiver found on LAN yet. Tap 'Wireless Receiver :8080' on Kindle first.",
        }

    @app.post("/api/kindle/push-now")
    def push_current_frame_to_kindle() -> dict[str, object]:
        """Render the current frame and push directly to the Kindle port 8080 receiver."""
        runtime_state = state_store.snapshot()
        rendered_frame, _ = coordinator.render_active_frame()
        push_result = push_png_to_kindle(
            kindle_ip=runtime_state.kindle_device_ip,
            kindle_port=runtime_state.kindle_push_port,
            png_bytes=rendered_frame.png_bytes,
            full_refresh=True,
        )
        return {
            "ok": push_result.ok,
            "status_code": push_result.status_code,
            "message": push_result.message,
        }

    return app


def main() -> None:
    """CLI entry point starting Uvicorn on configured host and port."""
    import uvicorn

    settings = AppSettings.from_root()
    lan_ip = detect_local_lan_ip()
    print(f"Kindle Desk Hub listening on http://{lan_ip}:{settings.port} (local: http://127.0.0.1:{settings.port})")
    print(f"KOReader Wireless OPDS feed: http://{lan_ip}:{settings.port}/opds")
    uvicorn.run(
        create_app(settings=settings),
        host=settings.host,
        port=settings.port,
        log_level=os.environ.get("UVICORN_LOG_LEVEL", "info"),
    )


if __name__ == "__main__":
    main()
