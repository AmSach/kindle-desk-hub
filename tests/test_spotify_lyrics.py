"""Tests for Spotify playback polling, OAuth token refresh, sp_dc, and LRCLIB fallback."""

from __future__ import annotations

from pathlib import Path

import httpx

from kindle_desk_hub.config import AppSettings
from kindle_desk_hub.spotify_lyrics import (
    LyricCue,
    SpotifyLyricsService,
    find_active_lyric_index,
    parse_lrc_timestamps,
)
from kindle_desk_hub.state_store import StateStore
from kindle_desk_hub.windows_media import LocalMediaState


def test_lrc_parsing_and_active_cue_matching() -> None:
    """LRC timestamps parse in order and match active cue by progress_ms."""
    raw_lrc = """
    [ti:Demo]
    [00:02.50]First line
    [00:10.00][00:25.00]Repeated chorus line
    [00:15.20]Middle verse
    """
    cues = parse_lrc_timestamps(raw_lrc)
    assert [cue.start_ms for cue in cues] == [2500, 10000, 15200, 25000]
    assert find_active_lyric_index(cues, 1000) == 0
    assert find_active_lyric_index(cues, 10500) == 1
    assert find_active_lyric_index(cues, 16000) == 2
    assert find_active_lyric_index(cues, 26000) == 3


def test_spotify_service_uses_sp_dc_and_falls_back_to_lrclib(tmp_path: Path) -> None:
    """Service fetches Spotify timed lyrics with sp_dc and falls back to LRCLIB on failure."""
    settings = AppSettings.from_root(tmp_path)
    store = StateStore(settings)
    store.update(spotify_access_token="initial-token", spotify_sp_dc_cookie="cookie-val")

    call_log: list[str] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        call_log.append(url_str)
        if "me/player/currently-playing" in url_str:
            return httpx.Response(
                200,
                json={
                    "is_playing": True,
                    "progress_ms": 6000,
                    "item": {
                        "id": "track123",
                        "name": "Starlight",
                        "duration_ms": 200000,
                        "artists": [{"name": "Muse"}],
                        "album": {"name": "Black Holes"},
                    },
                },
            )
        if "open.spotify.com/get_access_token" in url_str:
            return httpx.Response(200, json={"accessToken": "web-player-jwt", "accessTokenExpirationTimestampMs": 9999999999000})
        if "color-lyrics/v2/track/track123" in url_str:
            return httpx.Response(
                200,
                json={
                    "lyrics": {
                        "lines": [
                            {"startTimeMs": "1000", "words": "Far away"},
                            {"startTimeMs": "5000", "words": "This ship is taking me far away"},
                        ]
                    }
                },
            )
        if "lrclib.net/api/get" in url_str:
            return httpx.Response(
                200,
                json={"syncedLyrics": "[00:01.00]Fallback line one\n[00:05.00]Fallback line two"},
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    service = SpotifyLyricsService(
        state_store=store,
        cache_dir=settings.cache_dir,
        http_client=mock_client,
        local_media_reader=lambda: None,
    )

    snapshot = service.get_live_snapshot()
    assert snapshot.track_title == "Starlight"
    assert snapshot.lyrics_source == "SPOTIFY"
    assert snapshot.active_index == 1
    assert snapshot.cues[snapshot.active_index].text == "This ship is taking me far away"

    # Now test LRCLIB fallback when sp_dc is cleared on a second track.
    store.update(spotify_sp_dc_cookie="")
    source_fallback, fallback_cues = service.resolve_synced_lyrics(
        track_id="track999",
        track_title="Fallback Song",
        artist_name="Test Artist",
        album_name="Test Album",
        duration_ms=180000,
        sp_dc_cookie="",
    )
    assert source_fallback == "LRCLIB"
    assert isinstance(fallback_cues[0], LyricCue)
    assert fallback_cues[1].text == "Fallback line two"


def test_spotify_service_refreshes_expired_token_on_401(tmp_path: Path) -> None:
    """Service exchanges refresh_token on 401 and retries currently-playing."""
    settings = AppSettings.from_root(tmp_path)
    store = StateStore(settings)
    store.update(
        spotify_client_id="cid",
        spotify_client_secret="csec",
        spotify_refresh_token="refresh-abc",
        spotify_access_token="expired-tok",
    )

    attempt_counter = {"player_calls": 0}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if "accounts.spotify.com/api/token" in url_str:
            return httpx.Response(200, json={"access_token": "fresh-tok", "expires_in": 3600})
        if "me/player/currently-playing" in url_str:
            attempt_counter["player_calls"] += 1
            if attempt_counter["player_calls"] == 1:
                return httpx.Response(401, json={"error": {"status": 401}})
            assert request.headers["Authorization"] == "Bearer fresh-tok"
            return httpx.Response(204)
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    service = SpotifyLyricsService(
        state_store=store,
        cache_dir=settings.cache_dir,
        http_client=mock_client,
        local_media_reader=lambda: None,
    )
    snapshot = service.get_live_snapshot()
    assert attempt_counter["player_calls"] == 2
    assert snapshot.lyrics_source == "IDLE"
    assert store.snapshot().spotify_access_token == "fresh-tok"


def test_windows_smtc_zero_login_and_lrclib_search_fallback(tmp_path: Path) -> None:
    """Service reads local Windows SMTC playback with no OAuth and searches LRCLIB on /get 404."""
    settings = AppSettings.from_root(tmp_path)
    store = StateStore(settings)

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if "lrclib.net/api/get" in url_str:
            return httpx.Response(404)
        if "lrclib.net/api/search" in url_str:
            return httpx.Response(
                200,
                json=[
                    {"duration": 210.0, "syncedLyrics": "[00:01.00]Far duration"},
                    {"duration": 179.0, "syncedLyrics": "[00:02.00]Matched line\n[00:10.00]Active SMTC lyric"},
                ],
            )
        return httpx.Response(404)

    mock_media = LocalMediaState(
        app_id="Spotify.exe",
        track_title="All For Me",
        artist_name="Mariah the Scientist",
        album_name="RY RY WORLD",
        progress_ms=11500,
        duration_ms=174000,
        is_playing=True,
    )
    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    service = SpotifyLyricsService(
        state_store=store,
        cache_dir=settings.cache_dir,
        http_client=mock_client,
        local_media_reader=lambda: mock_media,
    )

    snapshot = service.get_live_snapshot()
    assert snapshot.track_title == "All For Me"
    assert snapshot.lyrics_source == "LRCLIB"
    assert snapshot.cues[snapshot.active_index].text == "Active SMTC lyric"
