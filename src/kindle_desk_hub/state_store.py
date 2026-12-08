"""Thread-safe runtime state persistence for Kindle Desk Hub.

Stores the active display mode, hosted PNG slideshow parameters, PDF page cursor,
leaderboard setup, Spotify runtime tokens, and optional Kindle push IP.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

from kindle_desk_hub.config import AppSettings

DisplayMode = Literal["spotify", "clock", "leaderboard", "png", "pdf"]
DisplayOrientation = Literal["portrait", "landscape_right", "landscape_left"]


@dataclass
class LeaderboardEntry:
    """Single row displayed in the e-ink leaderboard showcase."""

    rank: int
    name: str
    score: str
    delta: str = ""
    subtitle: str = ""


@dataclass
class RuntimeState:
    """Mutable hub state persisted cleanly to JSON inside data/."""

    active_mode: DisplayMode = "spotify"
    display_orientation: DisplayOrientation = "portrait"
    clock_24h: bool = False
    active_png_filename: str = ""
    png_slideshow_enabled: bool = False
    png_slideshow_seconds: int = 30
    png_fit_mode: Literal["contain", "cover"] = "contain"
    png_dither_enabled: bool = True
    active_pdf_filename: str = ""
    active_pdf_page: int = 0
    pdf_contrast_boost: float = 1.25
    spotify_demo_mode: bool = False
    spotify_client_id: str = ""
    spotify_client_secret: str = ""
    spotify_refresh_token: str = ""
    spotify_access_token: str = ""
    spotify_token_expires_at: float = 0.0
    spotify_sp_dc_cookie: str = ""
    leaderboard_source: Literal["custom", "github", "json_url"] = "custom"
    leaderboard_title: str = "Desk Sprint Leaderboard"
    leaderboard_subtitle: str = "Updated live via Kindle Desk Hub"
    leaderboard_github_query: str = "topic:e-ink"
    leaderboard_json_url: str = ""
    leaderboard_entries: list[dict[str, str | int]] = field(
        default_factory=lambda: [
            {"rank": 1, "name": "Kindle PW3 Hub", "score": "1,448 pts", "delta": "+12%", "subtitle": "300 PPI E-Ink"},
            {"rank": 2, "name": "Spotify Sync Engine", "score": "1,190 pts", "delta": "+8%", "subtitle": "LRCLIB + sp_dc"},
            {"rank": 3, "name": "KOReader Wireless", "score": "980 pts", "delta": "+5%", "subtitle": "OPDS + PDF Stream"},
            {"rank": 4, "name": "Push Receiver 8080", "score": "845 pts", "delta": "+3%", "subtitle": "LuaJIT FBInk"},
        ]
    )
    kindle_device_ip: str = ""
    kindle_push_port: int = 8080
    last_kindle_poll_epoch: float = 0.0
    last_kindle_user_agent: str = ""
    force_full_refresh_nonce: int = 0
    mode_changed_epoch: float = field(default_factory=time.time)


class StateStore:
    """Thread-safe manager wrapping RuntimeState with atomic JSON persistence."""

    def __init__(self, settings: AppSettings) -> None:
        self._settings = settings
        self._lock = threading.RLock()
        self._state = self._load_or_initialize()

    def _load_or_initialize(self) -> RuntimeState:
        """Load persisted JSON state and merge environment defaults when empty."""
        # Step 1: Start with fresh default dataclass values.
        loaded_state = RuntimeState(
            kindle_device_ip=self._settings.default_kindle_ip,
            kindle_push_port=self._settings.kindle_push_port,
        )

        # Step 2: Overlay persisted runtime_config.json if present and valid.
        config_path: Path = self._settings.runtime_config_path
        if config_path.is_file():
            try:
                raw_payload = json.loads(config_path.read_text(encoding="utf-8"))
                valid_fields = set(asdict(loaded_state).keys())
                filtered_payload = {
                    field_name: field_value
                    for field_name, field_value in raw_payload.items()
                    if field_name in valid_fields
                }
                loaded_state = RuntimeState(**filtered_payload)
            except (OSError, ValueError, TypeError):
                pass

        # Step 3: Fill missing credentials from .env/environment without overwriting UI updates.
        if not loaded_state.spotify_client_id and self._settings.spotify_client_id:
            loaded_state.spotify_client_id = self._settings.spotify_client_id
        if not loaded_state.spotify_client_secret and self._settings.spotify_client_secret:
            loaded_state.spotify_client_secret = self._settings.spotify_client_secret
        if not loaded_state.spotify_refresh_token and self._settings.spotify_refresh_token:
            loaded_state.spotify_refresh_token = self._settings.spotify_refresh_token
        if not loaded_state.spotify_access_token and self._settings.spotify_access_token:
            loaded_state.spotify_access_token = self._settings.spotify_access_token
        if not loaded_state.spotify_sp_dc_cookie and self._settings.spotify_sp_dc_cookie:
            loaded_state.spotify_sp_dc_cookie = self._settings.spotify_sp_dc_cookie
        if not loaded_state.kindle_device_ip and self._settings.default_kindle_ip:
            loaded_state.kindle_device_ip = self._settings.default_kindle_ip

        return loaded_state

    def _save_locked(self) -> None:
        """Persist current state atomically via temp file rename."""
        temp_path = self._settings.runtime_config_path.with_suffix(".tmp")
        serialized = json.dumps(asdict(self._state), indent=2)
        temp_path.write_text(serialized, encoding="utf-8")
        temp_path.replace(self._settings.runtime_config_path)

    def snapshot(self) -> RuntimeState:
        """Return a shallow copy snapshot of the current runtime state."""
        with self._lock:
            return RuntimeState(**asdict(self._state))

    def update(self, **changes: object) -> RuntimeState:
        """Apply validated field updates and persist immediately to disk."""
        with self._lock:
            previous_mode = self._state.active_mode
            previous_orientation = self._state.display_orientation
            for field_name, field_value in changes.items():
                if hasattr(self._state, field_name):
                    setattr(self._state, field_name, field_value)
            if self._state.active_mode != previous_mode or self._state.display_orientation != previous_orientation:
                self._state.mode_changed_epoch = time.time()
                self._state.force_full_refresh_nonce += 1
            self._save_locked()
            return RuntimeState(**asdict(self._state))

    def request_full_refresh(self) -> int:
        """Increment nonce so the next Kindle frame triggers a full e-ink flash."""
        with self._lock:
            self._state.force_full_refresh_nonce += 1
            self._save_locked()
            return self._state.force_full_refresh_nonce

    def record_kindle_poll(self, user_agent: str, client_ip: str = "") -> None:
        """Update live telemetry and auto-capture non-loopback Kindle LAN IP."""
        with self._lock:
            self._state.last_kindle_poll_epoch = time.time()
            self._state.last_kindle_user_agent = user_agent
            cleaned_ip = client_ip.strip()
            if cleaned_ip and cleaned_ip not in ("127.0.0.1", "::1", "localhost", "testclient"):
                if self._state.kindle_device_ip != cleaned_ip:
                    self._state.kindle_device_ip = cleaned_ip
                    self._save_locked()
