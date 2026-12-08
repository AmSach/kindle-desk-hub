"""Tests for 1072x1448 e-ink rendering, image conversion, and frame hashing."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from kindle_desk_hub.e_ink_renderer import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    render_hosted_image_frame,
    render_leaderboard_frame,
    render_placeholder_frame,
    render_spotify_lyrics_frame,
    render_table_clock_frame,
)


def test_spotify_lyrics_frame_dimensions_and_delta_hash() -> None:
    """Rendered Spotify frames must be 1072x1448 grayscale PNG and hash by active cue."""
    sample_lines = ["First verse line", "Second active line", "Third upcoming line", "Fourth line"]

    frame_early = render_spotify_lyrics_frame(
        track_title="Midnight Ink",
        artist_name="Paperwhite Quartet",
        album_name="Desk Sessions",
        progress_ms=5100,
        duration_ms=180000,
        is_playing=True,
        lyrics_source="LRCLIB",
        lyric_lines=sample_lines,
        active_line_index=1,
        current_time_text="1:50 AM",
    )
    frame_same_line = render_spotify_lyrics_frame(
        track_title="Midnight Ink",
        artist_name="Paperwhite Quartet",
        album_name="Desk Sessions",
        progress_ms=5900,
        duration_ms=180000,
        is_playing=True,
        lyrics_source="LRCLIB",
        lyric_lines=sample_lines,
        active_line_index=1,
        current_time_text="1:50 AM",
    )
    frame_next_minute = render_spotify_lyrics_frame(
        track_title="Midnight Ink",
        artist_name="Paperwhite Quartet",
        album_name="Desk Sessions",
        progress_ms=5950,
        duration_ms=180000,
        is_playing=True,
        lyrics_source="LRCLIB",
        lyric_lines=sample_lines,
        active_line_index=1,
        current_time_text="1:51 AM",
    )
    frame_next_line = render_spotify_lyrics_frame(
        track_title="Midnight Ink",
        artist_name="Paperwhite Quartet",
        album_name="Desk Sessions",
        progress_ms=9200,
        duration_ms=180000,
        is_playing=True,
        lyrics_source="LRCLIB",
        lyric_lines=sample_lines,
        active_line_index=2,
        current_time_text="1:51 AM",
    )

    with Image.open(io.BytesIO(frame_early.png_bytes)) as opened_image:
        assert opened_image.size == (DEFAULT_WIDTH, DEFAULT_HEIGHT)
        assert opened_image.mode == "L"

    assert frame_early.recommended_poll_ms >= 5000
    assert frame_early.content_hash == frame_same_line.content_hash
    assert frame_early.content_hash != frame_next_minute.content_hash
    assert frame_next_minute.content_hash != frame_next_line.content_hash


def test_landscape_mode_renders_wide_preview_and_rotated_hardware_frame() -> None:
    """Landscape frames render upright 1448x1072 previews and rotate to 1072x1448 for PW3."""
    landscape_right = render_spotify_lyrics_frame(
        track_title="Wide Lyrics",
        artist_name="Desk Quartet",
        album_name="Landscape",
        progress_ms=4000,
        duration_ms=120000,
        is_playing=True,
        lyrics_source="DEMO",
        lyric_lines=["Line one", "Line two"],
        active_line_index=0,
        orientation="landscape_right",
        current_time_text="01:52",
        clock_24h=True,
    )
    landscape_left = render_spotify_lyrics_frame(
        track_title="Wide Lyrics",
        artist_name="Desk Quartet",
        album_name="Landscape",
        progress_ms=4000,
        duration_ms=120000,
        is_playing=True,
        lyrics_source="DEMO",
        lyric_lines=["Line one", "Line two"],
        active_line_index=0,
        orientation="landscape_left",
        current_time_text="01:52",
        clock_24h=True,
    )

    with Image.open(io.BytesIO(landscape_right.preview_png_bytes)) as preview_img:
        assert preview_img.size == (DEFAULT_HEIGHT, DEFAULT_WIDTH)
    with Image.open(io.BytesIO(landscape_right.png_bytes)) as hw_img:
        assert hw_img.size == (DEFAULT_WIDTH, DEFAULT_HEIGHT)
    assert landscape_right.png_bytes != landscape_left.png_bytes


def test_table_clock_renders_portrait_and_landscape_with_minute_hash() -> None:
    """Table clock renders crisp 1072x1448 hardware PNGs and updates hash per minute."""
    from datetime import datetime

    clock_a = render_table_clock_frame(
        now_playing_summary="Playing: Midnight - Quartet",
        orientation="landscape_right",
        now_dt=datetime(2026, 12, 9, 1, 58),
    )
    clock_b = render_table_clock_frame(
        now_playing_summary="Playing: Midnight - Quartet",
        orientation="landscape_right",
        now_dt=datetime(2026, 12, 9, 1, 59),
    )
    with Image.open(io.BytesIO(clock_a.preview_png_bytes)) as preview_img:
        assert preview_img.size == (DEFAULT_HEIGHT, DEFAULT_WIDTH)
    with Image.open(io.BytesIO(clock_a.png_bytes)) as hw_img:
        assert hw_img.size == (DEFAULT_WIDTH, DEFAULT_HEIGHT)
    assert clock_a.content_hash != clock_b.content_hash


def test_paged_lyrics_blocks_flash_only_on_page_flip() -> None:
    """Lyrics render in 6-line portrait or 5-line landscape blocks, refreshing cleanly on page flip."""
    lines = [f"Lyric line number {idx + 1}" for idx in range(12)]

    portrait_line_0 = render_spotify_lyrics_frame(
        track_title="Paged Song",
        artist_name="Serif Artist",
        album_name="",
        progress_ms=1000,
        duration_ms=100000,
        is_playing=True,
        lyrics_source="LRCLIB",
        lyric_lines=lines,
        active_line_index=0,
        orientation="portrait",
        current_time_text="2:10 AM",
    )
    portrait_line_3 = render_spotify_lyrics_frame(
        track_title="Paged Song",
        artist_name="Serif Artist",
        album_name="",
        progress_ms=5000,
        duration_ms=100000,
        is_playing=True,
        lyrics_source="LRCLIB",
        lyric_lines=lines,
        active_line_index=3,
        orientation="portrait",
        current_time_text="2:10 AM",
    )
    portrait_line_6 = render_spotify_lyrics_frame(
        track_title="Paged Song",
        artist_name="Serif Artist",
        album_name="",
        progress_ms=12000,
        duration_ms=100000,
        is_playing=True,
        lyrics_source="LRCLIB",
        lyric_lines=lines,
        active_line_index=6,
        orientation="portrait",
        current_time_text="2:10 AM",
    )
    landscape_line_5 = render_spotify_lyrics_frame(
        track_title="Paged Song",
        artist_name="Serif Artist",
        album_name="",
        progress_ms=10000,
        duration_ms=100000,
        is_playing=True,
        lyrics_source="LRCLIB",
        lyric_lines=lines,
        active_line_index=5,
        orientation="landscape_right",
        current_time_text="2:10 AM",
    )

    assert portrait_line_0.full_refresh_recommended is True
    assert portrait_line_3.full_refresh_recommended is False
    assert portrait_line_6.full_refresh_recommended is True
    assert landscape_line_5.full_refresh_recommended is True


def test_hosted_png_conversion_contain_and_cover(tmp_path: Path) -> None:
    """RGBA images convert cleanly onto white e-ink backgrounds in both fit modes."""
    source_path = tmp_path / "sample_rgba.png"
    rgba_sample = Image.new("RGBA", (800, 400), (30, 120, 220, 180))
    rgba_sample.save(source_path, format="PNG")

    contained = render_hosted_image_frame(source_path, fit_mode="contain", dither_enabled=True)
    covered = render_hosted_image_frame(source_path, fit_mode="cover", dither_enabled=False)

    for rendered in (contained, covered):
        with Image.open(io.BytesIO(rendered.png_bytes)) as opened_image:
            assert opened_image.size == (DEFAULT_WIDTH, DEFAULT_HEIGHT)
            assert opened_image.mode == "L"


def test_leaderboard_and_placeholder_render_cleanly() -> None:
    """Leaderboard and placeholder views render valid 1072x1448 grayscale PNG payloads."""
    board_frame = render_leaderboard_frame(
        title="Sprint Top Contributors",
        subtitle="Week 49",
        source_label="LOCAL",
        entries=[
            {"rank": 1, "name": "Alice", "score": "420 pts", "delta": "+15%", "subtitle": "Core"},
            {"rank": 2, "name": "Bob", "score": "310 pts", "delta": "+4%", "subtitle": "Infra"},
        ],
        updated_label="12:30",
    )
    placeholder_frame = render_placeholder_frame(
        mode_name="Hosted PNGs",
        headline="No Images Yet",
        instruction_text="Upload an image from your PC.",
        server_url="http://127.0.0.1:8787",
    )

    for rendered in (board_frame, placeholder_frame):
        with Image.open(io.BytesIO(rendered.png_bytes)) as opened_image:
            assert opened_image.size == (DEFAULT_WIDTH, DEFAULT_HEIGHT)
            assert opened_image.mode == "L"


def test_table_clock_quotes_rotate_every_minute_and_todo_scroll_renders() -> None:
    """Table clock quotes rotate every minute from the massive curated library and To-Do view scrolls cleanly."""
    from datetime import datetime
    from kindle_desk_hub.e_ink_renderer import CLOCK_QUOTES, select_clock_quote
    from kindle_desk_hub.state_store import default_startup_todos

    q_a, _ = select_clock_quote(datetime(2026, 12, 9, 3, 12))
    q_b, _ = select_clock_quote(datetime(2026, 12, 9, 3, 13))
    q_c, _ = select_clock_quote(datetime(2026, 12, 9, 3, 14))
    assert len(CLOCK_QUOTES) >= 1000
    assert q_a != q_b
    assert q_b != q_c

    clock_rendered = render_table_clock_frame(
        orientation="landscape_right",
        now_dt=datetime(2026, 12, 9, 3, 15),
    )
    todos = default_startup_todos()
    todos[0]["done"] = True
    todos[0]["delta"] = "DONE"
    board_top = render_leaderboard_frame(
        title="BAIS Startup To-Do",
        subtitle="Execution Queue",
        source_label="TODO (15/16)",
        entries=todos,
        updated_label="03:35",
        orientation="landscape_right",
        scroll_offset=0,
    )
    board_scrolled = render_leaderboard_frame(
        title="BAIS Startup To-Do",
        subtitle="Execution Queue",
        source_label="TODO (15/16)",
        entries=todos,
        updated_label="03:35",
        orientation="landscape_right",
        scroll_offset=8,
    )
    assert board_top.preview_png_bytes != board_scrolled.preview_png_bytes
    with Image.open(io.BytesIO(clock_rendered.preview_png_bytes)) as clk_img:
        assert clk_img.size == (DEFAULT_HEIGHT, DEFAULT_WIDTH)
    with Image.open(io.BytesIO(board_scrolled.preview_png_bytes)) as sc_img:
        assert sc_img.size == (DEFAULT_HEIGHT, DEFAULT_WIDTH)
