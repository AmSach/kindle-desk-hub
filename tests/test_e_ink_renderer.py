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
    )

    with Image.open(io.BytesIO(frame_early.png_bytes)) as opened_image:
        assert opened_image.size == (DEFAULT_WIDTH, DEFAULT_HEIGHT)
        assert opened_image.mode == "L"

    assert frame_early.content_hash == frame_same_line.content_hash
    assert frame_early.content_hash != frame_next_line.content_hash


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
