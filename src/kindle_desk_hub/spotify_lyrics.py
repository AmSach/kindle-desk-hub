"""Spotify Now Playing polling, OAuth + PKCE refresh, cover art, and synced lyrics resolution.

Supports official Spotify OAuth (Client Secret or secret-less PKCE), Windows SMTC
live playback + album artwork, LRCLIB synced lyrics, and clean iTunes metadata enrichment.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import httpx

from kindle_desk_hub.state_store import RuntimeState, StateStore
from kindle_desk_hub.windows_media import LocalMediaState, read_local_spotify_smtc

SPOTIFY_ACCOUNTS_BASE = "https://accounts.spotify.com"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"
SPOTIFY_SERVER_TIME_URL = "https://open.spotify.com/api/server-time"
SPOTIFY_WEB_API_TOKEN_URL = "https://open.spotify.com/api/token"
SPOTIFY_CLIENT_TOKEN_URL = "https://clienttoken.spotify.com/v1/clienttoken"
SPOTIFY_CONNECT_STATE_URL = "https://gue1-spclient.spotify.com/connect-state/v1/devices/hobs_kindle_desk_hub_01"
SPOTIFY_SECRETS_MIRROR_URL = "https://raw.githubusercontent.com/xyloflake/spot-secrets-go/refs/heads/main/secrets/secretDict.json"
SPOTIFY_WEB_PLAYER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SPOTIFY_FALLBACK_TOTP_VER = "61"
SPOTIFY_FALLBACK_TOTP_SECRET = [44, 55, 47, 42, 70, 40, 34, 114, 76, 74, 50, 111, 120, 97, 75, 76, 94, 102, 43, 69, 49, 120, 118, 80, 64, 78]
SPOTIFY_COLOR_LYRICS_URL = "https://spclient.wg.spotify.com/color-lyrics/v2/track"
LRCLIB_API_URL = "https://lrclib.net/api/get"
LRCLIB_SEARCH_URL = "https://lrclib.net/api/search"
ITUNES_SEARCH_URL = "https://itunes.apple.com/search"

LRC_LINE_PATTERN = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")


@dataclass(frozen=True)
class LyricCue:
    """Single timestamped lyric line in milliseconds."""

    start_ms: int
    text: str


@dataclass(frozen=True)
class PlaybackSnapshot:
    """Normalized live playback state returned to the renderer and web studio."""

    track_id: str
    track_title: str
    artist_name: str
    album_name: str
    progress_ms: int
    duration_ms: int
    is_playing: bool
    lyrics_source: str
    cues: list[LyricCue]
    active_index: int
    status_notice: str = ""
    cover_image_bytes: bytes | None = None
    track_meta_line: str = ""


def parse_lrc_timestamps(raw_lrc: str) -> list[LyricCue]:
    """Parse standard LRC timed lyrics into sorted LyricCue entries."""
    # Step 1: Parse every timestamp bracket per line (handling multi-tag lines like [00:10.00][01:20.00]).
    parsed_cues: list[LyricCue] = []
    for raw_line in raw_lrc.splitlines():
        matches = list(LRC_LINE_PATTERN.finditer(raw_line))
        if not matches:
            continue
        last_match_end = matches[-1].end()
        lyric_body = raw_line[last_match_end:].strip()
        if not lyric_body:
            lyric_body = "..."
        for timestamp_match in matches:
            minutes_value = int(timestamp_match.group(1))
            seconds_value = int(timestamp_match.group(2))
            fraction_raw = timestamp_match.group(3) or "0"
            millis_value = int(fraction_raw.ljust(3, "0")[:3])
            total_ms = (minutes_value * 60 * 1000) + (seconds_value * 1000) + millis_value
            parsed_cues.append(LyricCue(start_ms=total_ms, text=lyric_body))

    # Step 2: Sort chronologically so active index lookup is monotonic.
    parsed_cues.sort(key=lambda cue_item: cue_item.start_ms)
    return parsed_cues


def find_active_lyric_index(cues: list[LyricCue], progress_ms: int) -> int:
    """Return the index of the currently active lyric line at progress_ms."""
    if not cues:
        return -1

    active_idx = 0
    for candidate_idx, cue_item in enumerate(cues):
        if cue_item.start_ms <= progress_ms + 250:
            active_idx = candidate_idx
        else:
            break
    return active_idx


def generate_spotify_web_totp(secret_bytes: list[int], timestamp_seconds: int) -> str:
    """Compute a 6-digit Spotify Web Player TOTP from obfuscated secret byte vector."""
    decoded_digits = "".join(str(byte_val ^ ((idx % 33) + 9)) for idx, byte_val in enumerate(secret_bytes))
    counter_bytes = struct.pack(">Q", int(timestamp_seconds) // 30)
    hmac_digest = hmac.new(decoded_digits.encode("utf-8"), counter_bytes, hashlib.sha1).digest()
    offset = hmac_digest[-1] & 0x0F
    binary_code = struct.unpack(">I", hmac_digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{binary_code % 1000000:06d}"


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a (code_verifier, code_challenge) S256 PKCE pair for secretless OAuth."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_spotify_authorize_url(
    client_id: str,
    redirect_uri: str,
    state_token: str = "kindle-desk-hub",
    code_challenge: str = "",
) -> str:
    """Build Spotify OAuth authorize URL for playback read scopes (with optional PKCE)."""
    params: dict[str, str] = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": "user-read-currently-playing user-read-playback-state",
        "state": state_token,
        "show_dialog": "true",
    }
    if code_challenge:
        params["code_challenge_method"] = "S256"
        params["code_challenge"] = code_challenge
    return f"{SPOTIFY_ACCOUNTS_BASE}/authorize?{urlencode(params)}"


def exchange_authorization_code(
    code: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    http_client: httpx.Client | None = None,
    code_verifier: str = "",
) -> dict[str, object]:
    """Exchange an OAuth authorization code (confidential or PKCE) for tokens."""
    # Step 1: Build form body and attach Basic header only when client_secret exists.
    headers: dict[str, str] = {}
    form_data: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
    }
    if code_verifier:
        form_data["client_id"] = client_id
        form_data["code_verifier"] = code_verifier
    elif client_secret:
        raw_pair = f"{client_id}:{client_secret}".encode("utf-8")
        basic_auth = base64.b64encode(raw_pair).decode("ascii")
        headers["Authorization"] = f"Basic {basic_auth}"
    else:
        form_data["client_id"] = client_id

    # Step 2: Submit form POST to Spotify accounts token endpoint.
    if http_client is not None:
        response = http_client.post(f"{SPOTIFY_ACCOUNTS_BASE}/api/token", headers=headers, data=form_data, timeout=10.0)
        response.raise_for_status()
        return dict(response.json())

    with httpx.Client(timeout=10.0) as local_client:
        response = local_client.post(f"{SPOTIFY_ACCOUNTS_BASE}/api/token", headers=headers, data=form_data)
        response.raise_for_status()
        return dict(response.json())


def refresh_spotify_access_token(
    refresh_token: str,
    client_id: str,
    client_secret: str = "",
    http_client: httpx.Client | None = None,
) -> dict[str, object]:
    """Refresh an expired Spotify OAuth access token (supports confidential or PKCE)."""
    headers: dict[str, str] = {}
    form_data: dict[str, str] = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }
    if client_secret:
        raw_pair = f"{client_id}:{client_secret}".encode("utf-8")
        basic_auth = base64.b64encode(raw_pair).decode("ascii")
        headers["Authorization"] = f"Basic {basic_auth}"
    else:
        form_data["client_id"] = client_id

    if http_client is not None:
        response = http_client.post(f"{SPOTIFY_ACCOUNTS_BASE}/api/token", headers=headers, data=form_data, timeout=10.0)
        response.raise_for_status()
        return dict(response.json())

    with httpx.Client(timeout=10.0) as local_client:
        response = local_client.post(f"{SPOTIFY_ACCOUNTS_BASE}/api/token", headers=headers, data=form_data)
        response.raise_for_status()
        return dict(response.json())


class SpotifyLyricsService:
    """Coordinated Spotify playback poller, cover art fetcher, and synced lyrics resolver."""

    def __init__(
        self,
        state_store: StateStore,
        cache_dir: Path,
        http_client: httpx.Client | None = None,
        local_media_reader: object | None = None,
    ) -> None:
        self._state_store = state_store
        self._lyrics_cache_dir = cache_dir / "lyrics"
        self._covers_cache_dir = cache_dir / "covers"
        self._lyrics_cache_dir.mkdir(parents=True, exist_ok=True)
        self._covers_cache_dir.mkdir(parents=True, exist_ok=True)
        self._http_client = http_client
        self._local_media_reader = local_media_reader if local_media_reader is not None else read_local_spotify_smtc
        self._lock = threading.RLock()
        self._last_poll_epoch: float = 0.0
        self._last_snapshot: PlaybackSnapshot | None = None
        self._last_playback_fetched_epoch: float = 0.0
        self._memory_lyrics_cache: dict[str, tuple[str, list[LyricCue]]] = {}
        self._memory_artwork_cache: dict[str, tuple[bytes | None, str]] = {}
        self._memory_track_info_cache: dict[str, tuple[str, str, str, str]] = {}
        self._web_token: str = ""
        self._web_client_token: str = ""
        self._web_token_expires_at: float = 0.0
        self._totp_secrets_cache: dict[str, list[int]] | None = None
        self._demo_started_epoch: float = time.time()

    def _run_get(self, url: str, headers: dict[str, str] | None = None, params: dict[str, object] | None = None) -> httpx.Response:
        """Execute an HTTP GET using injected test client or short-lived httpx.Client."""
        if self._http_client is not None:
            return self._http_client.get(url, headers=headers, params=params, timeout=10.0)
        with httpx.Client(timeout=10.0) as local_client:
            return local_client.get(url, headers=headers, params=params)

    def get_demo_snapshot(self) -> PlaybackSnapshot:
        """Generate a live looping demo track so users can test e-ink lyrics immediately."""
        demo_cues = [
            LyricCue(0, "Midnight ink glows softly on your desk"),
            LyricCue(4000, "Three hundred pixels crisp without the glare"),
            LyricCue(8500, "Every beat arrives over local Wi-Fi"),
            LyricCue(13000, "Zero cloud accounts, zero noisy feeds"),
            LyricCue(17500, "Partial refresh keeps the paper calm"),
            LyricCue(22000, "Switch to leaderboards or drop a PDF"),
            LyricCue(26500, "Built for Paperwhite 3 on 5.16.2.1.1"),
        ]
        demo_duration_ms = 32000
        elapsed_ms = int(((time.time() - self._demo_started_epoch) * 1000) % demo_duration_ms)
        active_index = find_active_lyric_index(demo_cues, elapsed_ms)
        return PlaybackSnapshot(
            track_id="demo-track-pw3",
            track_title="Paperwhite Desk Session (Demo)",
            artist_name="Kindle Desk Hub",
            album_name="E-Ink Sync Preview",
            progress_ms=elapsed_ms,
            duration_ms=demo_duration_ms,
            is_playing=True,
            lyrics_source="DEMO",
            cues=demo_cues,
            active_index=active_index,
            status_notice="Demo active - play Spotify or connect OAuth.",
            track_meta_line="2026   |   ELECTRONIC   |   DEMO PREVIEW",
        )

    def _resolve_track_artwork_and_meta(
        self,
        cache_slug: str,
        track_title: str,
        artist_name: str,
        smtc_thumb: bytes | None = None,
        spotify_cover_url: str = "",
        release_year: str = "",
        track_number_info: str = "",
    ) -> tuple[bytes | None, str]:
        """Resolve cached album cover bytes and release metadata cleanly without blocking polls."""
        # Step 1: Return cached cover + metadata immediately if resolved previously.
        if cache_slug in self._memory_artwork_cache:
            cached_bytes, cached_meta = self._memory_artwork_cache[cache_slug]
            return (cached_bytes or smtc_thumb), cached_meta

        # Step 2: Check disk metadata/cover cache before hitting network.
        cover_path = self._covers_cache_dir / f"{cache_slug}.img"
        meta_path = self._covers_cache_dir / f"{cache_slug}.meta"
        disk_cover = cover_path.read_bytes() if cover_path.is_file() else None
        disk_meta = meta_path.read_text(encoding="utf-8") if meta_path.is_file() else ""
        if disk_meta or disk_cover is not None:
            resolved_cover = disk_cover or smtc_thumb
            self._memory_artwork_cache[cache_slug] = (resolved_cover, disk_meta)
            return resolved_cover, disk_meta

        # Step 3: Fetch cover bytes (SMTC first, else Spotify URL, else iTunes public search).
        final_cover = smtc_thumb
        meta_parts: list[str] = []
        if release_year:
            meta_parts.append(release_year)
        if track_number_info:
            meta_parts.append(track_number_info)

        # Skip external HTTP calls in mocked unit tests unless http_client isn't injected or responds ok.
        final_cover, meta_parts = self._enrich_from_remote_sources(
            final_cover=final_cover,
            meta_parts=meta_parts,
            track_title=track_title,
            artist_name=artist_name,
            spotify_cover_url=spotify_cover_url,
        )
        final_meta = "   |   ".join(part for part in meta_parts if part)

        if final_cover:
            try:
                cover_path.write_bytes(final_cover)
            except OSError:
                pass
        if final_meta:
            try:
                meta_path.write_text(final_meta, encoding="utf-8")
            except OSError:
                pass

        self._memory_artwork_cache[cache_slug] = (final_cover, final_meta)
        return final_cover, final_meta

    def _download_cover_bytes(self, image_url: str) -> bytes | None:
        """Download cover art bytes safely with shallow control flow."""
        if not image_url or self._http_client is not None:
            return None
        try:
            with httpx.Client(timeout=2.5) as local_client:
                resp = local_client.get(image_url)
                if resp.status_code == 200 and len(resp.content) > 200:
                    return resp.content
        except Exception:
            return None
        return None

    def _query_itunes_track_info(self, track_title: str, artist_name: str) -> dict[str, object]:
        """Query open iTunes Search API for release year, genre, track #, and art URL."""
        if self._http_client is not None:
            return {}
        try:
            with httpx.Client(timeout=2.5) as local_client:
                resp = local_client.get(
                    ITUNES_SEARCH_URL,
                    params={"term": f"{artist_name} {track_title}".strip(), "entity": "song", "limit": 1},
                )
                if resp.status_code != 200:
                    return {}
                results = resp.json().get("results") or []
                return dict(results[0]) if results else {}
        except Exception:
            return {}

    def _enrich_from_remote_sources(
        self,
        final_cover: bytes | None,
        meta_parts: list[str],
        track_title: str,
        artist_name: str,
        spotify_cover_url: str,
    ) -> tuple[bytes | None, list[str]]:
        """Optionally download Spotify album art and fetch release year/genre from iTunes."""
        if final_cover is None and spotify_cover_url:
            final_cover = self._download_cover_bytes(spotify_cover_url)

        itunes_row = self._query_itunes_track_info(track_title=track_title, artist_name=artist_name)
        if not itunes_row:
            return final_cover, meta_parts

        rel_year = str(itunes_row.get("releaseDate") or "")[:4]
        genre = str(itunes_row.get("primaryGenreName") or "").upper()
        trk_no = itunes_row.get("trackNumber")
        trk_cnt = itunes_row.get("trackCount")
        if rel_year and rel_year not in meta_parts:
            meta_parts.insert(0, rel_year)
        if genre:
            meta_parts.append(genre)
        if trk_no and trk_cnt:
            meta_parts.append(f"TRACK {trk_no} OF {trk_cnt}")
        if final_cover is None and itunes_row.get("artworkUrl100"):
            hi_res_url = str(itunes_row["artworkUrl100"]).replace("100x100bb", "400x400bb")
            final_cover = self._download_cover_bytes(hi_res_url)

        return final_cover, meta_parts

    def get_live_snapshot(self) -> PlaybackSnapshot:
        """Return interpolated live Spotify playback + synced lyrics snapshot."""
        runtime_state = self._state_store.snapshot()

        # Step 1: Use demo playback explicitly when user enables Demo Preview.
        if runtime_state.spotify_demo_mode:
            return self.get_demo_snapshot()

        # Step 2: Interpolate local progress_ms between short API/SMTC polls.
        with self._lock:
            now_epoch = time.time()
            if self._last_snapshot is not None and (now_epoch - self._last_poll_epoch) < 1.2:
                return self._interpolate_snapshot(self._last_snapshot, now_epoch)

        # Step 3: Prefer Spotify Web API when OAuth tokens exist; otherwise read Windows SMTC.
        has_oauth_creds = bool(runtime_state.spotify_access_token or runtime_state.spotify_refresh_token)
        fresh_snapshot = (
            self._poll_spotify_playback(runtime_state)
            if has_oauth_creds
            else self._poll_local_windows_media()
        )

        # Step 4: If OAuth was idle/absent, try Windows SMTC then sp_dc Connect State directly.
        if has_oauth_creds and fresh_snapshot.lyrics_source in ("IDLE", "NONE", "ERROR"):
            local_snapshot = self._poll_local_windows_media()
            if local_snapshot is not None:
                fresh_snapshot = local_snapshot

        if (fresh_snapshot is None or fresh_snapshot.lyrics_source in ("IDLE", "NONE", "ERROR")) and runtime_state.spotify_sp_dc_cookie:
            cookie_snapshot = self._poll_sp_dc_connect_state(runtime_state.spotify_sp_dc_cookie)
            if cookie_snapshot is not None:
                fresh_snapshot = cookie_snapshot

        if fresh_snapshot is None:
            demo_snapshot = self.get_demo_snapshot()
            fresh_snapshot = PlaybackSnapshot(
                **{
                    **demo_snapshot.__dict__,
                    "status_notice": "No active Spotify playback on PC - showing Demo.",
                }
            )

        with self._lock:
            self._last_poll_epoch = time.time()
            self._last_playback_fetched_epoch = self._last_poll_epoch
            self._last_snapshot = fresh_snapshot
        return fresh_snapshot

    def _interpolate_snapshot(self, cached: PlaybackSnapshot, now_epoch: float) -> PlaybackSnapshot:
        """Advance track progress_ms smoothly between external playback polls."""
        if not cached.is_playing:
            return cached
        delta_ms = int((now_epoch - self._last_playback_fetched_epoch) * 1000)
        interpolated_ms = min(cached.duration_ms, cached.progress_ms + delta_ms)
        return PlaybackSnapshot(
            **{
                **cached.__dict__,
                "progress_ms": interpolated_ms,
                "active_index": find_active_lyric_index(cached.cues, interpolated_ms),
            }
        )

    def _poll_local_windows_media(self) -> PlaybackSnapshot | None:
        """Read currently playing track from Windows SMTC and resolve artwork + synced lyrics."""
        local_state = self._local_media_reader() if callable(self._local_media_reader) else None
        if not isinstance(local_state, LocalMediaState):
            return None

        cache_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", f"smtc_{local_state.artist_name}_{local_state.track_title}")
        lyrics_source, lyric_cues = self.resolve_synced_lyrics(
            track_id=cache_slug,
            track_title=local_state.track_title,
            artist_name=local_state.artist_name,
            album_name=local_state.album_name,
            duration_ms=local_state.duration_ms,
            sp_dc_cookie="",
        )
        cover_bytes, track_meta = self._resolve_track_artwork_and_meta(
            cache_slug=cache_slug,
            track_title=local_state.track_title,
            artist_name=local_state.artist_name,
            smtc_thumb=local_state.thumbnail_bytes,
        )
        notice_text = (
            f"Windows Spotify ({lyrics_source})"
            if lyric_cues
            else "No synced lyrics found on LRCLIB for this track."
        )
        return PlaybackSnapshot(
            track_id=cache_slug,
            track_title=local_state.track_title,
            artist_name=local_state.artist_name,
            album_name=local_state.album_name,
            progress_ms=local_state.progress_ms,
            duration_ms=local_state.duration_ms,
            is_playing=local_state.is_playing,
            lyrics_source=lyrics_source,
            cues=lyric_cues,
            active_index=find_active_lyric_index(lyric_cues, local_state.progress_ms),
            status_notice=notice_text,
            cover_image_bytes=cover_bytes,
            track_meta_line=track_meta,
        )

    def _ensure_valid_access_token(self, runtime_state: RuntimeState) -> str:
        """Return a fresh access token, refreshing automatically when near expiry."""
        now_epoch = time.time()
        token_missing_or_expired = (
            not runtime_state.spotify_access_token
            or (runtime_state.spotify_token_expires_at > 0 and now_epoch >= runtime_state.spotify_token_expires_at - 45)
        )
        can_refresh = bool(runtime_state.spotify_refresh_token and runtime_state.spotify_client_id)
        if token_missing_or_expired and can_refresh:
            token_payload = refresh_spotify_access_token(
                refresh_token=runtime_state.spotify_refresh_token,
                client_id=runtime_state.spotify_client_id,
                client_secret=runtime_state.spotify_client_secret,
                http_client=self._http_client,
            )
            new_access_token = str(token_payload.get("access_token", ""))
            expires_in = int(token_payload.get("expires_in", 3600))
            updated_refresh = str(token_payload.get("refresh_token") or runtime_state.spotify_refresh_token)
            self._state_store.update(
                spotify_access_token=new_access_token,
                spotify_refresh_token=updated_refresh,
                spotify_token_expires_at=time.time() + expires_in,
            )
            return new_access_token
        return runtime_state.spotify_access_token

    def _poll_spotify_playback(self, runtime_state: RuntimeState) -> PlaybackSnapshot:
        """Call Spotify Web API currently-playing endpoint with 401 refresh retry."""
        try:
            access_token = self._ensure_valid_access_token(runtime_state)
            response = self._run_get(
                f"{SPOTIFY_API_BASE}/me/player/currently-playing",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if response.status_code == 401 and runtime_state.spotify_refresh_token and runtime_state.spotify_client_id:
                self._state_store.update(spotify_token_expires_at=1.0)
                refreshed_state = self._state_store.snapshot()
                access_token = self._ensure_valid_access_token(refreshed_state)
                response = self._run_get(
                    f"{SPOTIFY_API_BASE}/me/player/currently-playing",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
        except httpx.HTTPError as http_error:
            return PlaybackSnapshot(
                track_id="",
                track_title="Spotify Connection Issue",
                artist_name="Check token or network",
                album_name="",
                progress_ms=0,
                duration_ms=1,
                is_playing=False,
                lyrics_source="NONE",
                cues=[],
                active_index=-1,
                status_notice=f"Spotify request failed: {http_error}",
            )

        if response.status_code == 204 or not response.content:
            return PlaybackSnapshot(
                track_id="",
                track_title="Nothing Playing on Spotify",
                artist_name="Start a song on any Spotify device",
                album_name="",
                progress_ms=0,
                duration_ms=1,
                is_playing=False,
                lyrics_source="IDLE",
                cues=[],
                active_index=-1,
                status_notice="Spotify is currently idle.",
            )

        if response.status_code >= 400:
            return PlaybackSnapshot(
                track_id="",
                track_title="Spotify Auth Error",
                artist_name=f"HTTP {response.status_code}",
                album_name="",
                progress_ms=0,
                duration_ms=1,
                is_playing=False,
                lyrics_source="ERROR",
                cues=[],
                active_index=-1,
                status_notice="Spotify rejected token. Re-authorize in Studio.",
            )

        payload = response.json()
        track_item = payload.get("item") or {}
        if not track_item:
            return PlaybackSnapshot(
                track_id="",
                track_title="Podcast or Unsupported Item",
                artist_name="Spotify",
                album_name="",
                progress_ms=int(payload.get("progress_ms") or 0),
                duration_ms=1,
                is_playing=bool(payload.get("is_playing", False)),
                lyrics_source="NONE",
                cues=[],
                active_index=-1,
                status_notice="Non-track item playing.",
            )

        track_id = str(track_item.get("id") or "")
        track_title = str(track_item.get("name") or "Unknown Track")
        artists_list = track_item.get("artists") or []
        artist_name = ", ".join(str(artist.get("name", "")) for artist in artists_list if artist.get("name")) or "Unknown Artist"
        album_obj = track_item.get("album") or {}
        album_name = str(album_obj.get("name") or "")
        album_images = album_obj.get("images") or []
        cover_url = str(album_images[0].get("url") or "") if album_images else ""
        release_year = str(album_obj.get("release_date") or "")[:4]
        track_num = track_item.get("track_number")
        total_tracks = album_obj.get("total_tracks")
        track_num_tag = f"TRACK {track_num} OF {total_tracks}" if (track_num and total_tracks) else ""

        duration_ms = int(track_item.get("duration_ms") or 1)
        progress_ms = int(payload.get("progress_ms") or 0)
        is_playing = bool(payload.get("is_playing", False))

        lyrics_source, lyric_cues = self.resolve_synced_lyrics(
            track_id=track_id,
            track_title=track_title,
            artist_name=artist_name,
            album_name=album_name,
            duration_ms=duration_ms,
            sp_dc_cookie=runtime_state.spotify_sp_dc_cookie,
        )
        cover_bytes, track_meta = self._resolve_track_artwork_and_meta(
            cache_slug=track_id or re.sub(r"[^a-zA-Z0-9_-]+", "_", f"sp_{artist_name}_{track_title}"),
            track_title=track_title,
            artist_name=artist_name,
            spotify_cover_url=cover_url,
            release_year=release_year,
            track_number_info=track_num_tag,
        )
        notice_text = "" if lyric_cues else "No synced lyrics found for this track yet."
        return PlaybackSnapshot(
            track_id=track_id,
            track_title=track_title,
            artist_name=artist_name,
            album_name=album_name,
            progress_ms=progress_ms,
            duration_ms=duration_ms,
            is_playing=is_playing,
            lyrics_source=lyrics_source,
            cues=lyric_cues,
            active_index=find_active_lyric_index(lyric_cues, progress_ms),
            status_notice=notice_text,
            cover_image_bytes=cover_bytes,
            track_meta_line=track_meta,
        )

    def resolve_synced_lyrics(
        self,
        track_id: str,
        track_title: str,
        artist_name: str,
        album_name: str,
        duration_ms: int,
        sp_dc_cookie: str,
    ) -> tuple[str, list[LyricCue]]:
        """Fetch synced lyrics via cache -> optional sp_dc -> open LRCLIB fallback."""
        cache_key = track_id or f"{artist_name}__{track_title}".lower().replace("/", "_")

        # Step 1: Check fast in-memory and JSON disk cache.
        if cache_key in self._memory_lyrics_cache:
            return self._memory_lyrics_cache[cache_key]

        disk_cache_path = self._lyrics_cache_dir / f"{cache_key}.json"
        if disk_cache_path.is_file():
            try:
                cached_json = json.loads(disk_cache_path.read_text(encoding="utf-8"))
                cached_cues = [LyricCue(int(row["start_ms"]), str(row["text"])) for row in cached_json.get("cues", [])]
                cached_source = str(cached_json.get("source", "CACHE"))
                if cached_cues:
                    self._memory_lyrics_cache[cache_key] = (cached_source, cached_cues)
                    return cached_source, cached_cues
            except (OSError, ValueError, KeyError):
                pass

        # Step 2: Try Spotify internal color-lyrics endpoint when user supplies sp_dc cookie.
        resolved_source = "NONE"
        resolved_cues: list[LyricCue] = []
        if sp_dc_cookie and track_id:
            resolved_cues = self._fetch_spotify_internal_lyrics(track_id=track_id, sp_dc_cookie=sp_dc_cookie)
            if resolved_cues:
                resolved_source = "SPOTIFY"

        # Step 3: Fall back automatically to LRCLIB open synced-lyrics API.
        if not resolved_cues:
            resolved_cues = self._fetch_lrclib_lyrics(
                track_title=track_title,
                artist_name=artist_name,
                album_name=album_name,
                duration_ms=duration_ms,
            )
            if resolved_cues:
                resolved_source = "LRCLIB"

        # Step 4: Cache non-empty lyrics so repeated polls never hit external servers.
        if resolved_cues:
            self._memory_lyrics_cache[cache_key] = (resolved_source, resolved_cues)
            try:
                serialized = {
                    "source": resolved_source,
                    "cues": [{"start_ms": cue.start_ms, "text": cue.text} for cue in resolved_cues],
                }
                disk_cache_path.write_text(json.dumps(serialized), encoding="utf-8")
            except OSError:
                pass

        return resolved_source, resolved_cues

    def _run_json_request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        params: dict[str, object] | None = None,
        json_body: dict[str, object] | None = None,
    ) -> httpx.Response:
        """Execute HTTP method with optional JSON body via injected client or short-lived client."""
        if self._http_client is not None:
            return self._http_client.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=8.0,
            )
        with httpx.Client(timeout=8.0) as local_client:
            return local_client.request(method, url, headers=headers, params=params, json=json_body)

    def _select_totp_secret(self) -> tuple[str, list[int]]:
        """Return latest (version_key, secret_bytes) from cache, mirror, or baked v61 fallback."""
        if not self._totp_secrets_cache:
            self._totp_secrets_cache = self._fetch_totp_secrets_from_mirror()
        if self._totp_secrets_cache:
            latest_version = str(max(int(key) for key in self._totp_secrets_cache))
            return latest_version, self._totp_secrets_cache[latest_version]
        return SPOTIFY_FALLBACK_TOTP_VER, SPOTIFY_FALLBACK_TOTP_SECRET

    def _fetch_totp_secrets_from_mirror(self) -> dict[str, list[int]] | None:
        """Fetch public TOTP version vectors when reachable."""
        try:
            mirror_resp = self._run_get(SPOTIFY_SECRETS_MIRROR_URL)
            if mirror_resp.status_code != 200:
                return None
            mirror_data = mirror_resp.json()
            if not isinstance(mirror_data, dict) or not mirror_data:
                return None
            return {
                str(key): [int(item) for item in value]
                for key, value in mirror_data.items()
                if isinstance(value, list) and value
            }
        except (httpx.HTTPError, ValueError, TypeError):
            return None

    def _ensure_sp_dc_web_tokens(self, sp_dc_cookie: str) -> tuple[str, str]:
        """Exchange an active sp_dc cookie via TOTP (or legacy web endpoint) for tokens."""
        now_epoch = time.time()
        if self._web_token and (self._web_client_token or self._http_client is not None) and now_epoch < self._web_token_expires_at - 60:
            return self._web_token, self._web_client_token

        cookie_headers = {
            "Cookie": f"sp_dc={sp_dc_cookie}",
            "User-Agent": SPOTIFY_WEB_PLAYER_UA,
            "Referer": "https://open.spotify.com/",
            "Origin": "https://open.spotify.com",
        }
        time_resp = self._run_get(SPOTIFY_SERVER_TIME_URL, headers=cookie_headers)
        if time_resp.status_code == 200:
            server_time = int(time_resp.json().get("serverTime") or now_epoch)
            totp_ver, secret_bytes = self._select_totp_secret()
            token_resp = self._run_get(
                SPOTIFY_WEB_API_TOKEN_URL,
                headers=cookie_headers,
                params={
                    "reason": "init",
                    "productType": "web-player",
                    "totp": generate_spotify_web_totp(secret_bytes, int(now_epoch)),
                    "totpServer": generate_spotify_web_totp(secret_bytes, server_time),
                    "totpVer": totp_ver,
                },
            )
        else:
            token_resp = self._run_get(
                "https://open.spotify.com/get_access_token?reason=transport&productType=web_player",
                headers={"Cookie": f"sp_dc={sp_dc_cookie}", "User-Agent": "Mozilla/5.0"},
            )

        if token_resp.status_code >= 400:
            return "", ""
        token_json = token_resp.json()
        access_token = str(token_json.get("accessToken") or "")
        client_id = str(token_json.get("clientId") or "")
        expires_ms = int(token_json.get("accessTokenExpirationTimestampMs") or 0)
        if not access_token:
            return "", ""

        client_token = self._request_spotify_client_token(client_id) if client_id else ""
        self._web_token = access_token
        self._web_client_token = client_token
        self._web_token_expires_at = expires_ms / 1000.0 if expires_ms else (now_epoch + 1800)
        return self._web_token, self._web_client_token

    def _request_spotify_client_token(self, client_id: str) -> str:
        """Fetch optional Spotify Web Player client-token when client_id is returned."""
        ct_payload = {
            "client_data": {
                "client_version": "1.2.52.442",
                "client_id": client_id,
                "js_sdk_data": {
                    "device_brand": "unknown",
                    "device_model": "unknown",
                    "os": "windows",
                    "os_version": "NT 10.0",
                },
            }
        }
        ct_resp = self._run_json_request(
            "POST",
            SPOTIFY_CLIENT_TOKEN_URL,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            json_body=ct_payload,
        )
        if ct_resp.status_code != 200:
            return ""
        return str((ct_resp.json().get("granted_token") or {}).get("token") or "")

    def _resolve_public_track_meta(self, track_id: str) -> tuple[str, str, str, str]:
        """Resolve public track title, artist, album, and release year cleanly."""
        if track_id in self._memory_track_info_cache:
            return self._memory_track_info_cache[track_id]

        embed_meta = self._fetch_embed_track_meta(track_id)
        if embed_meta is not None:
            self._memory_track_info_cache[track_id] = embed_meta
            return embed_meta

        raw_html = self._fetch_public_track_html(track_id)
        parsed = self._parse_open_graph_track_meta(raw_html) if raw_html else ("Spotify Track", "Spotify", "", "")
        self._memory_track_info_cache[track_id] = parsed
        return parsed

    def _fetch_embed_track_meta(self, track_id: str) -> tuple[str, str, str, str] | None:
        """Read __NEXT_DATA__ entity metadata from Spotify lightweight /embed/track page."""
        try:
            embed_resp = self._run_get(
                f"https://open.spotify.com/embed/track/{track_id}",
                headers={"User-Agent": SPOTIFY_WEB_PLAYER_UA},
            )
            if embed_resp.status_code != 200:
                return None
            match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', embed_resp.text, re.S)
            if not match:
                return None
            payload = json.loads(match.group(1))
            entity = (((payload.get("props") or {}).get("pageProps") or {}).get("state") or {}).get("data", {}).get("entity", {})
            title = str(entity.get("name") or entity.get("title") or "").strip()
            artists = [str(item.get("name") or "").strip() for item in (entity.get("artists") or []) if isinstance(item, dict)]
            artist_name = ", ".join(item for item in artists if item) or "Spotify"
            rel_year = str(((entity.get("releaseDate") or {}).get("isoString") or ""))[:4]
            meta_line = f"{rel_year}  |  SPOTIFY CONNECT" if rel_year.isdigit() else "SPOTIFY CONNECT"
            if title:
                return title, artist_name, "", meta_line
        except (httpx.HTTPError, ValueError, TypeError):
            return None
        return None

    def _fetch_public_track_html(self, track_id: str) -> str:
        """Download public Open Graph HTML page for a Spotify track ID safely."""
        try:
            page_resp = self._run_get(
                f"https://open.spotify.com/track/{track_id}",
                headers={"User-Agent": SPOTIFY_WEB_PLAYER_UA},
            )
            return page_resp.text if page_resp.status_code == 200 else ""
        except httpx.HTTPError:
            return ""

    @staticmethod
    def _parse_open_graph_track_meta(raw_html: str) -> tuple[str, str, str, str]:
        """Extract title, artist, album, and year from Open Graph meta tags."""
        title = "Spotify Track"
        artist = "Spotify"
        album = ""
        meta_line = ""
        title_match = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', raw_html)
        desc_match = re.search(r'<meta[^>]+property="og:description"[^>]+content="([^"]+)"', raw_html)
        if title_match:
            title = html.unescape(title_match.group(1)).strip() or title
        if desc_match:
            desc_parts = [html.unescape(item).strip() for item in desc_match.group(1).split("·")]
            if desc_parts:
                artist = desc_parts[0] or artist
            if len(desc_parts) >= 2 and desc_parts[1].lower() not in ("song", "single"):
                album = desc_parts[1]
            if len(desc_parts) >= 4 and desc_parts[3].isdigit():
                meta_line = f"{desc_parts[3]}   |   SPOTIFY CONNECT"
        return title, artist, album, meta_line

    def _poll_sp_dc_connect_state(self, sp_dc_cookie: str) -> PlaybackSnapshot | None:
        """Read currently active Spotify playback via sp_dc Connect State without OAuth tokens."""
        try:
            web_token, client_token = self._ensure_sp_dc_web_tokens(sp_dc_cookie)
            if not web_token:
                return None

            req_headers = {
                "Authorization": f"Bearer {web_token}",
                "User-Agent": SPOTIFY_WEB_PLAYER_UA,
                "app-platform": "WebPlayer",
                "Accept": "application/json",
                "x-spotify-connection-id": "kindle_desk_os_conn_1",
            }
            if client_token:
                req_headers["client-token"] = client_token

            cs_resp = self._run_json_request(
                "PUT",
                SPOTIFY_CONNECT_STATE_URL,
                headers=req_headers,
                json_body={
                    "member_type": "CONNECT_STATE",
                    "device": {"device_info": {"capabilities": {"can_be_player": False, "hidden": True}}},
                },
            )
            if cs_resp.status_code == 401:
                self._web_token = ""
                return None
            if cs_resp.status_code >= 400:
                return None

            cs_payload = cs_resp.json()
            player_state = cs_payload.get("player_state") or {}
            track_obj = player_state.get("track") or {}
            track_uri = str(track_obj.get("uri") or "")
            if not track_uri.startswith("spotify:track:"):
                return None

            track_id = track_uri.rsplit(":", 1)[-1]
            track_title, artist_name, album_name, meta_line = self._resolve_public_track_meta(track_id)
            duration_ms = max(1, int(player_state.get("duration") or 1))
            base_pos = int(player_state.get("position_as_of_timestamp") or 0)
            state_ts = int(player_state.get("timestamp") or 0)
            server_now_ms = int(cs_payload.get("timestamp") or 0) or int(time.time() * 1000)
            playback_speed = float(player_state.get("playback_speed") or 1.0)
            is_playing = bool(player_state.get("is_playing")) and not bool(player_state.get("is_paused"))
            elapsed_ms = int(max(0, server_now_ms - state_ts) * playback_speed) if (is_playing and state_ts > 0) else 0
            progress_ms = min(duration_ms, base_pos + elapsed_ms)

            lyrics_source, lyric_cues = self.resolve_synced_lyrics(
                track_id=track_id,
                track_title=track_title,
                artist_name=artist_name,
                album_name=album_name,
                duration_ms=duration_ms,
                sp_dc_cookie=sp_dc_cookie,
            )
            cover_bytes, artwork_meta = self._resolve_track_artwork_and_meta(
                cache_slug=track_id,
                track_title=track_title,
                artist_name=artist_name,
            )
            return PlaybackSnapshot(
                track_id=track_id,
                track_title=track_title,
                artist_name=artist_name,
                album_name=album_name,
                progress_ms=progress_ms,
                duration_ms=duration_ms,
                is_playing=is_playing,
                lyrics_source=lyrics_source,
                cues=lyric_cues,
                active_index=find_active_lyric_index(lyric_cues, progress_ms),
                status_notice="Spotify Connect (sp_dc)" if lyric_cues else "Playing via sp_dc.",
                cover_image_bytes=cover_bytes,
                track_meta_line=artwork_meta or meta_line,
            )
        except (httpx.HTTPError, ValueError, TypeError):
            return None

    def _fetch_spotify_internal_lyrics(self, track_id: str, sp_dc_cookie: str) -> list[LyricCue]:
        """Fetch timed lyrics using the user's optional sp_dc web player cookie."""
        try:
            web_token, client_token = self._ensure_sp_dc_web_tokens(sp_dc_cookie)
            if not web_token:
                return []

            req_headers = {
                "Authorization": f"Bearer {web_token}",
                "app-platform": "WebPlayer",
                "User-Agent": SPOTIFY_WEB_PLAYER_UA,
            }
            if client_token:
                req_headers["client-token"] = client_token

            lyrics_resp = self._run_get(
                f"{SPOTIFY_COLOR_LYRICS_URL}/{track_id}",
                headers=req_headers,
                params={"format": "json", "market": "from_token"},
            )
            if lyrics_resp.status_code >= 400:
                return []

            raw_lines = (lyrics_resp.json().get("lyrics") or {}).get("lines") or []
            parsed_cues: list[LyricCue] = []
            for line_obj in raw_lines:
                words = str(line_obj.get("words") or "").strip()
                start_ms = int(line_obj.get("startTimeMs") or 0)
                if words:
                    parsed_cues.append(LyricCue(start_ms=start_ms, text=words))
            return parsed_cues
        except (httpx.HTTPError, ValueError, TypeError):
            return []

    def _fetch_lrclib_lyrics(
        self,
        track_title: str,
        artist_name: str,
        album_name: str,
        duration_ms: int,
    ) -> list[LyricCue]:
        """Fetch community time-synced LRC lyrics from LRCLIB exact get or fuzzy search."""
        headers = {"User-Agent": "KindleDeskHub/0.1 (local e-ink display)"}
        target_seconds = max(1, duration_ms // 1000)

        # Step 1: Try exact /api/get first when duration aligns closely.
        try:
            query_params: dict[str, object] = {
                "track_name": track_title,
                "artist_name": artist_name,
                "duration": target_seconds,
            }
            if album_name:
                query_params["album_name"] = album_name

            response = self._run_get(LRCLIB_API_URL, headers=headers, params=query_params)
            if response.status_code == 200:
                cues = self._extract_lrclib_cues(response.json())
                if cues:
                    return cues
        except (httpx.HTTPError, ValueError, TypeError):
            pass

        # Step 2: Fall back to /api/search to tolerate radio/album duration differences.
        return self._search_lrclib_lyrics(track_title, artist_name, target_seconds, headers)

    def _search_lrclib_lyrics(
        self,
        track_title: str,
        artist_name: str,
        target_seconds: int,
        headers: dict[str, str],
    ) -> list[LyricCue]:
        """Search LRCLIB and pick the closest-duration candidate with synced lyrics."""
        try:
            search_resp = self._run_get(
                LRCLIB_SEARCH_URL,
                headers=headers,
                params={"track_name": track_title, "artist_name": artist_name},
            )
            if search_resp.status_code >= 400:
                return []
            candidates = search_resp.json()
            if not isinstance(candidates, list) or not candidates:
                return []

            synced_candidates = [item for item in candidates if item.get("syncedLyrics")]
            ranked_pool = synced_candidates or candidates
            ranked_pool.sort(key=lambda item: abs(float(item.get("duration") or target_seconds) - target_seconds))
            return self._extract_lrclib_cues(ranked_pool[0])
        except (httpx.HTTPError, ValueError, TypeError):
            return []

    def _extract_lrclib_cues(self, payload: dict[str, object]) -> list[LyricCue]:
        """Extract synced or plain LyricCue entries from a single LRCLIB record."""
        synced_lrc = str(payload.get("syncedLyrics") or "")
        if synced_lrc:
            return parse_lrc_timestamps(synced_lrc)
        plain_lyrics = str(payload.get("plainLyrics") or "")
        if plain_lyrics:
            return [LyricCue(start_ms=0, text=line.strip()) for line in plain_lyrics.splitlines() if line.strip()]
        return []
