"""Windows Global System Media Transport Controls (SMTC) reader for local Spotify playback.

Reads active track metadata, playback state, optional album thumbnail bytes, and
millisecond-accurate position directly from Windows 10/11 without requiring OAuth.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

PLAYBACK_STATUS_PLAYING = 4


@dataclass(frozen=True)
class LocalMediaState:
    """Snapshot of an active Windows SMTC media session."""

    app_id: str
    track_title: str
    artist_name: str
    album_name: str
    progress_ms: int
    duration_ms: int
    is_playing: bool
    thumbnail_bytes: bytes | None = None


def _select_preferred_session(sessions: list[object]) -> object | None:
    """Prefer Spotify sessions, then any playing session, then the first session."""
    if not sessions:
        return None

    for session in sessions:
        app_id = str(getattr(session, "source_app_user_model_id", "")).lower()
        if "spotify" in app_id:
            return session

    for session in sessions:
        playback_info = session.get_playback_info()
        if int(playback_info.playback_status) == PLAYBACK_STATUS_PLAYING:
            return session

    return sessions[0]


async def _read_thumbnail_bytes_async(media_props: object) -> bytes | None:
    """Safely read PNG/JPEG thumbnail bytes from an SMTC media properties object."""
    thumbnail_ref = getattr(media_props, "thumbnail", None)
    if thumbnail_ref is None:
        return None

    try:
        from winrt.windows.storage.streams import DataReader

        stream = await thumbnail_ref.open_read_async()
        stream_size = int(getattr(stream, "size", 0) or 0)
        if stream_size <= 0 or stream_size > 4_000_000:
            return None

        reader = DataReader(stream.get_input_stream_at(0))
        await reader.load_async(stream_size)
        buffer = bytearray(stream_size)
        reader.read_bytes(buffer)
        return bytes(buffer)
    except Exception:
        return None


async def _query_smtc_async() -> LocalMediaState | None:
    """Asynchronously query Windows SMTC for the active Spotify or media session."""
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

    manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
    sessions = list(manager.get_sessions())
    chosen_session = _select_preferred_session(sessions)
    if chosen_session is None:
        return None

    media_props = await chosen_session.try_get_media_properties_async()
    playback_info = chosen_session.get_playback_info()
    timeline = chosen_session.get_timeline_properties()

    track_title = str(getattr(media_props, "title", "") or "").strip()
    artist_name = str(getattr(media_props, "artist", "") or "").strip()
    album_name = str(getattr(media_props, "album_title", "") or "").strip()
    if not track_title:
        return None

    is_playing = int(playback_info.playback_status) == PLAYBACK_STATUS_PLAYING
    duration_ms = max(1, int(timeline.end_time.total_seconds() * 1000))
    base_position_ms = max(0, int(timeline.position.total_seconds() * 1000))

    live_progress_ms = base_position_ms
    if is_playing and getattr(timeline, "last_updated_time", None) is not None:
        elapsed_ms = int((datetime.now(timezone.utc) - timeline.last_updated_time).total_seconds() * 1000)
        if 0 <= elapsed_ms < 600000:
            live_progress_ms = min(duration_ms, base_position_ms + elapsed_ms)

    thumbnail_bytes = await _read_thumbnail_bytes_async(media_props)
    return LocalMediaState(
        app_id=str(getattr(chosen_session, "source_app_user_model_id", "")),
        track_title=track_title,
        artist_name=artist_name or "Spotify",
        album_name=album_name,
        progress_ms=live_progress_ms,
        duration_ms=duration_ms,
        is_playing=is_playing,
        thumbnail_bytes=thumbnail_bytes,
    )


def read_local_spotify_smtc() -> LocalMediaState | None:
    """Safely read Windows SMTC media state inside sync or async server threads."""
    try:
        return asyncio.run(_query_smtc_async())
    except Exception:
        return None
