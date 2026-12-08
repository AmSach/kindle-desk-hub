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


LEGACY_DEMO_BOARD_NAMES = frozenset(
    {
        "Kindle PW3 Hub",
        "Spotify Sync Engine",
        "KOReader Wireless",
        "Push Receiver 8080",
    }
)

LEGACY_VERBOSE_BOARD_NAMES = frozenset(
    {
        "Clean Sandbox untracked files & tag v2.10.2",
        "Push rebased BAIS CI workflows (b06983b, 80ef665)",
    }
)


def default_startup_todos() -> list[dict[str, object]]:
    """Return a clean, human, prioritized BAIS Startup To-Do list across repo work and sprints."""
    return [
        {
            "rank": 1,
            "name": "Clean up Sandbox repo & tag v2.10",
            "score": "Today · P0",
            "delta": "OPEN",
            "subtitle": "Sort handwritten analytics notes & training logs, then freeze archive tag",
            "done": False,
        },
        {
            "rank": 2,
            "name": "Push CI workflows on Engine",
            "score": "Today · P0",
            "delta": "OPEN",
            "subtitle": "Land rebased workflow checks with clean YAML configuration",
            "done": False,
        },
        {
            "rank": 3,
            "name": "Refresh Engine README & package metadata",
            "score": "Today · P0",
            "delta": "OPEN",
            "subtitle": "Document linked v6.1.0 architecture, 17 corpora & test coverage",
            "done": False,
        },
        {
            "rank": 4,
            "name": "Run full model training & preflight checks",
            "score": "This Week · P0",
            "delta": "OPEN",
            "subtitle": "Verify all 8 preflight checks cleanly before next release cut",
            "done": False,
        },
        {
            "rank": 5,
            "name": "Draft open D2 Offer Protocol spec",
            "score": "This Week · P0",
            "delta": "OPEN",
            "subtitle": "Publish clean signed JSON-LD offer schema for public feedback",
            "done": False,
        },
        {
            "rank": 6,
            "name": "Port XBRL cost-floor helpers to Engine",
            "score": "Next · P1",
            "delta": "OPEN",
            "subtitle": "Move remaining public filing normalizers over from Sandbox",
            "done": False,
        },
        {
            "rank": 7,
            "name": "Sprint 1: Event backbone & tenant isolation",
            "score": "Wk 1-2 · S1",
            "delta": "INFRA",
            "subtitle": "Unified event contracts, Kafka stream & row-level tenant firewall",
            "done": False,
        },
        {
            "rank": 8,
            "name": "Sprint 2: Entity resolution & feature store",
            "score": "Wk 3-4 · S2",
            "delta": "DATA",
            "subtitle": "Account matching, graph sync & point-in-time feature pipelines",
            "done": False,
        },
        {
            "rank": 9,
            "name": "Sprint 3: Buying-committee model (A1)",
            "score": "Wk 5-6 · S3",
            "delta": "CORE",
            "subtitle": "Heterogeneous GNN & champion shift predictor",
            "done": False,
        },
        {
            "rank": 10,
            "name": "Sprint 4: Intent curves & closing ETA (A2)",
            "score": "Wk 7-8 · S4",
            "delta": "CORE",
            "subtitle": "Track continuous buyer momentum with calibrated close windows",
            "done": False,
        },
        {
            "rank": 11,
            "name": "Sprint 5: Outreach fatigue & silence guard",
            "score": "Wk 9-10 · S5",
            "delta": "GUARD",
            "subtitle": "Protect buyer attention with safe touch cadence limits",
            "done": False,
        },
        {
            "rank": 12,
            "name": "Sprint 6: Early deal slippage radar (G3)",
            "score": "Wk 11-12 · S6",
            "delta": "RISK",
            "subtitle": "Flag stalling deals 14+ days before quarter-end slips",
            "done": False,
        },
        {
            "rank": 13,
            "name": "Sprint 7: Bayesian revenue forecast (G2)",
            "score": "Wk 13-14 · S7",
            "delta": "FORECAST",
            "subtitle": "Defensible rep & team quota probability bands",
            "done": False,
        },
        {
            "rank": 14,
            "name": "Sprint 8: Reason codes & drift watch",
            "score": "Wk 15-16 · S8",
            "delta": "XAI",
            "subtitle": "Clear human explanations on every score plus live drift alerts",
            "done": False,
        },
        {
            "rank": 15,
            "name": "Sprints 9-11: Uplift, bandits & briefing",
            "score": "Wk 17-22 · MVP",
            "delta": "ACTION",
            "subtitle": "Discount lift policy & fast 15-second morning founder digest",
            "done": False,
        },
        {
            "rank": 16,
            "name": "Sprint 12: Harden infra & launch 3 pilots",
            "score": "Wk 23-24 · ALPHA",
            "delta": "LAUNCH",
            "subtitle": "Load test pipeline, red-team isolation & onboard first 3 B2B teams",
            "done": False,
        },
    ]


def _migrate_legacy_board_defaults(loaded_state: RuntimeState) -> None:
    """Upgrade untouched legacy placeholder or v1 verbose boards once cleanly."""
    # Step 1: Remove stale or corny default headings across persisted configs.
    corny_titles = {"", "Desk Sprint Leaderboard", "BAIS Startup To-Do", "Today & Sprint Focus"}
    if loaded_state.leaderboard_title in corny_titles:
        loaded_state.leaderboard_title = "Startup To-Do"
    corny_subs = {
        "",
        "Updated live via Kindle Desk Hub",
        "Prioritized Execution Queue (P0 -> Sprints)",
        "Stay sharp, ship what moves the needle",
    }
    if loaded_state.leaderboard_subtitle in corny_subs:
        loaded_state.leaderboard_subtitle = "Edit desk_hub/todo.txt on USB or manage here"

    # Step 2: Keep Sprint 3 headline within portrait margin width.
    for entry in loaded_state.leaderboard_entries:
        if isinstance(entry, dict) and entry.get("name") == "Sprint 3: Buying-committee graph model (A1)":
            entry["name"] = "Sprint 3: Buying-committee model (A1)"

    existing_names = {
        str(entry.get("name", ""))
        for entry in loaded_state.leaderboard_entries
        if isinstance(entry, dict)
    }
    if existing_names != LEGACY_DEMO_BOARD_NAMES and not LEGACY_VERBOSE_BOARD_NAMES.issubset(existing_names):
        return
    loaded_state.leaderboard_entries = default_startup_todos()
    loaded_state.board_scroll_offset = 0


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
    leaderboard_title: str = "Startup To-Do"
    leaderboard_subtitle: str = "Edit desk_hub/todo.txt on USB or manage here"
    leaderboard_github_query: str = "topic:e-ink"
    leaderboard_json_url: str = ""
    leaderboard_entries: list[dict[str, object]] = field(default_factory=default_startup_todos)
    board_scroll_offset: int = 0
    kindle_device_ip: str = ""
    kindle_push_port: int = 8080
    last_kindle_poll_epoch: float = 0.0
    last_kindle_user_agent: str = ""
    last_kindle_endpoint: str = ""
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

        _migrate_legacy_board_defaults(loaded_state)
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

    def record_kindle_poll(self, user_agent: str, client_ip: str = "", endpoint: str = "") -> None:
        """Update live telemetry and auto-capture non-loopback Kindle LAN IP."""
        cleaned_ip = client_ip.strip()
        is_browser_agent = user_agent.lower().startswith("mozilla/")
        is_loopback = cleaned_ip in ("", "127.0.0.1", "::1", "localhost")
        if is_browser_agent and is_loopback:
            return

        with self._lock:
            self._state.last_kindle_poll_epoch = time.time()
            self._state.last_kindle_user_agent = user_agent
            if endpoint:
                self._state.last_kindle_endpoint = endpoint
            if cleaned_ip and cleaned_ip not in ("127.0.0.1", "::1", "localhost", "testclient"):
                if self._state.kindle_device_ip != cleaned_ip:
                    self._state.kindle_device_ip = cleaned_ip
                    self._save_locked()
