"""E-Ink canvas renderer tuned for Kindle Paperwhite 3 (1072x1448, 300 PPI).

All output images are emitted as 8-bit grayscale ("L") PNG bytes with explicit
typography wrapping, high-contrast spacing, and deterministic content hashes.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Literal

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

DEFAULT_WIDTH = 1072
DEFAULT_HEIGHT = 1448

FONT_CANDIDATES_REGULAR = (
    Path("C:/Windows/Fonts/segoeui.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
)
FONT_CANDIDATES_BOLD = (
    Path("C:/Windows/Fonts/segoeuib.ttf"),
    Path("C:/Windows/Fonts/arialbd.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
)
FONT_CANDIDATES_MONO = (
    Path("C:/Windows/Fonts/consola.ttf"),
    Path("C:/Windows/Fonts/cour.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
)


@dataclass(frozen=True)
class RenderedFrame:
    """Container holding encoded PNG bytes and metadata for Kindle caching."""

    png_bytes: bytes
    content_hash: str
    width: int
    height: int
    recommended_poll_ms: int
    full_refresh_recommended: bool


def load_font(size_px: int, variant: Literal["regular", "bold", "mono"] = "regular") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Resolve the first available TrueType font on the host OS."""
    # Step 1: Pick the font path candidate list for the requested weight.
    candidate_map = {
        "regular": FONT_CANDIDATES_REGULAR,
        "bold": FONT_CANDIDATES_BOLD,
        "mono": FONT_CANDIDATES_MONO,
    }
    for font_path in candidate_map[variant]:
        if font_path.is_file():
            try:
                return ImageFont.truetype(str(font_path), size=size_px)
            except OSError:
                continue

    # Step 2: Fall back gracefully to Pillow's built-in bitmap font in minimal environments.
    return ImageFont.load_default()


def wrap_text_to_width(
    draw_context: ImageDraw.ImageDraw,
    raw_text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_pixel_width: int,
) -> list[str]:
    """Wrap text cleanly at word boundaries to fit within max_pixel_width."""
    # Step 1: Normalize whitespace and short-circuit empty strings.
    cleaned_words = raw_text.strip().split()
    if not cleaned_words:
        return []

    # Step 2: Greedily pack words per line using exact font bbox width measurements.
    wrapped_lines: list[str] = []
    current_line_words: list[str] = []

    for current_word in cleaned_words:
        candidate_line = " ".join([*current_line_words, current_word])
        candidate_box = draw_context.textbbox((0, 0), candidate_line, font=font)
        candidate_width = candidate_box[2] - candidate_box[0]

        if candidate_width <= max_pixel_width or not current_line_words:
            current_line_words.append(current_word)
            continue

        wrapped_lines.append(" ".join(current_line_words))
        current_line_words = [current_word]

    if current_line_words:
        wrapped_lines.append(" ".join(current_line_words))

    return wrapped_lines


def truncate_line_with_ellipsis(
    draw_context: ImageDraw.ImageDraw,
    raw_text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_pixel_width: int,
) -> str:
    """Truncate a single line with '...' if its pixel width exceeds max_pixel_width."""
    # Step 1: Return unchanged if the text already fits comfortably.
    normalized = " ".join(raw_text.strip().split())
    full_box = draw_context.textbbox((0, 0), normalized, font=font)
    if (full_box[2] - full_box[0]) <= max_pixel_width:
        return normalized

    # Step 2: Trim characters from the right until text + '...' fits inside the bound.
    trimmed_text = normalized
    while len(trimmed_text) > 1:
        trimmed_text = trimmed_text[:-1].rstrip()
        candidate = f"{trimmed_text}..."
        candidate_box = draw_context.textbbox((0, 0), candidate, font=font)
        if (candidate_box[2] - candidate_box[0]) <= max_pixel_width:
            return candidate
    return "..."


def encode_grayscale_png(canvas: Image.Image) -> bytes:
    """Encode an 8-bit grayscale Pillow Image into compact PNG bytes."""
    # Step 1: Ensure strict 8-bit grayscale mode for e-ink framebuffer compatibility.
    grayscale_canvas = canvas.convert("L")
    output_buffer = io.BytesIO()
    grayscale_canvas.save(output_buffer, format="PNG", optimize=True)
    return output_buffer.getvalue()


def compute_bytes_hash(payload: bytes) -> str:
    """Return a short deterministic SHA-256 hex digest for delta change detection."""
    return hashlib.sha256(payload).hexdigest()[:16]


def format_milliseconds(duration_ms: int) -> str:
    """Convert non-negative milliseconds into mm:ss display string."""
    total_seconds = max(0, duration_ms // 1000)
    minutes_part = total_seconds // 60
    seconds_part = total_seconds % 60
    return f"{minutes_part}:{seconds_part:02d}"


def draw_header_bar(
    draw_context: ImageDraw.ImageDraw,
    screen_width: int,
    badge_text: str,
    right_status_text: str,
) -> int:
    """Draw a high-contrast header strip and return the y-offset below the divider."""
    # Step 1: Render black badge pill on the top-left and monospace status on the right.
    font_badge = load_font(24, "bold")
    font_meta = load_font(24, "mono")
    horizontal_margin = 56
    top_margin = 48

    badge_box = draw_context.textbbox((0, 0), badge_text, font=font_badge)
    badge_text_height = badge_box[3] - badge_box[1]
    badge_width = (badge_box[2] - badge_box[0]) + 34
    badge_height = badge_text_height + 24
    draw_context.rounded_rectangle(
        [horizontal_margin, top_margin, horizontal_margin + badge_width, top_margin + badge_height],
        radius=10,
        fill=15,
    )
    draw_context.text((horizontal_margin + 17, top_margin + 12 - badge_box[1]), badge_text, font=font_badge, fill=250)

    # Step 2: Right-align status indicator text on the same baseline.
    status_box = draw_context.textbbox((0, 0), right_status_text, font=font_meta)
    status_width = status_box[2] - status_box[0]
    draw_context.text(
        (screen_width - horizontal_margin - status_width, top_margin + 10),
        right_status_text,
        font=font_meta,
        fill=70,
    )

    # Step 3: Draw crisp 2px horizontal hairline rule.
    divider_y = top_margin + badge_height + 24
    draw_context.line([(horizontal_margin, divider_y), (screen_width - horizontal_margin, divider_y)], fill=180, width=2)
    return divider_y + 28


def render_spotify_lyrics_frame(
    track_title: str,
    artist_name: str,
    album_name: str,
    progress_ms: int,
    duration_ms: int,
    is_playing: bool,
    lyrics_source: str,
    lyric_lines: list[str],
    active_line_index: int,
    status_notice: str = "",
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
) -> RenderedFrame:
    """Render an e-ink optimized live Spotify lyrics display frame."""
    # Step 1: Create crisp pure-white e-ink canvas and header bar.
    canvas = Image.new("L", (screen_width, screen_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 56
    usable_width = screen_width - (horizontal_margin * 2)

    playback_badge = "PLAYING" if is_playing else "PAUSED"
    cursor_y = draw_header_bar(
        draw_context=draw_context,
        screen_width=screen_width,
        badge_text=f"SPOTIFY  {playback_badge}",
        right_status_text=f"LYRICS: {lyrics_source.upper()}",
    )

    # Step 2: Render track title, artist/album subtitle, and playback progress bar.
    font_title = load_font(52, "bold")
    font_artist = load_font(32, "regular")
    font_mono = load_font(24, "mono")

    safe_title = truncate_line_with_ellipsis(draw_context, track_title or "No Track Active", font_title, usable_width)
    draw_context.text((horizontal_margin, cursor_y), safe_title, font=font_title, fill=0)
    cursor_y += 66

    subtitle_raw = artist_name if not album_name else f"{artist_name}  |  {album_name}"
    safe_subtitle = truncate_line_with_ellipsis(draw_context, subtitle_raw or "Connect Spotify or enable Demo", font_artist, usable_width)
    draw_context.text((horizontal_margin, cursor_y), safe_subtitle, font=font_artist, fill=85)
    cursor_y += 50

    clamped_duration = max(duration_ms, 1)
    progress_ratio = min(1.0, max(0.0, progress_ms / clamped_duration))
    bar_height = 10
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, screen_width - horizontal_margin, cursor_y + bar_height],
        radius=5,
        fill=220,
    )
    filled_width = max(12, int(usable_width * progress_ratio))
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, horizontal_margin + filled_width, cursor_y + bar_height],
        radius=5,
        fill=10,
    )
    cursor_y += 22

    time_left = format_milliseconds(progress_ms)
    time_right = format_milliseconds(duration_ms)
    draw_context.text((horizontal_margin, cursor_y), time_left, font=font_mono, fill=70)
    right_box = draw_context.textbbox((0, 0), time_right, font=font_mono)
    draw_context.text((screen_width - horizontal_margin - (right_box[2] - right_box[0]), cursor_y), time_right, font=font_mono, fill=70)
    cursor_y += 46

    draw_context.line([(horizontal_margin, cursor_y), (screen_width - horizontal_margin, cursor_y)], fill=200, width=2)
    cursor_y += 42

    # Step 3: Draw synced lyric window (1 previous line, bold highlighted active card, 4 upcoming lines).
    if not lyric_lines:
        empty_message = status_notice or "Waiting for active Spotify playback or synced lyrics."
        font_notice = load_font(38, "regular")
        for wrapped_line in wrap_text_to_width(draw_context, empty_message, font_notice, usable_width):
            draw_context.text((horizontal_margin, cursor_y), wrapped_line, font=font_notice, fill=70)
            cursor_y += 54
    else:
        cursor_y = _draw_lyrics_window(
            draw_context=draw_context,
            lyric_lines=lyric_lines,
            active_line_index=active_line_index,
            start_y=cursor_y,
            horizontal_margin=horizontal_margin,
            usable_width=usable_width,
            max_y=screen_height - 96,
        )

    # Step 4: Render subtle footer note at the bottom edge.
    footer_text = status_notice or "Kindle PW3 Wireless Hub  |  Swipe down from top to exit"
    footer_font = load_font(22, "mono")
    safe_footer = truncate_line_with_ellipsis(draw_context, footer_text, footer_font, usable_width)
    draw_context.text((horizontal_margin, screen_height - 54), safe_footer, font=footer_font, fill=120)

    encoded_png = encode_grayscale_png(canvas)
    # Step 5: Hash song + active lyric index (not second-by-second bar noise) to minimize e-ink flashes.
    delta_signature = f"spotify|{track_title}|{artist_name}|{is_playing}|{active_line_index}|{status_notice}".encode("utf-8")
    return RenderedFrame(
        png_bytes=encoded_png,
        content_hash=compute_bytes_hash(delta_signature),
        width=screen_width,
        height=screen_height,
        recommended_poll_ms=800 if is_playing else 4000,
        full_refresh_recommended=False,
    )


def _draw_lyrics_window(
    draw_context: ImageDraw.ImageDraw,
    lyric_lines: list[str],
    active_line_index: int,
    start_y: int,
    horizontal_margin: int,
    usable_width: int,
    max_y: int,
) -> int:
    """Render previous, highlighted active, and upcoming lyric lines cleanly without overlap."""
    font_prev = load_font(36, "regular")
    font_active = load_font(48, "bold")
    font_next = load_font(36, "regular")
    cursor_y = start_y

    # Step 1: Render one muted context line before the active lyric if available.
    if active_line_index > 0:
        previous_line = lyric_lines[active_line_index - 1]
        for wrapped_line in wrap_text_to_width(draw_context, previous_line, font_prev, usable_width)[:2]:
            draw_context.text((horizontal_margin, cursor_y), wrapped_line, font=font_prev, fill=145)
            cursor_y += 48
        cursor_y += 22

    # Step 2: Render the active line inside a solid high-contrast dark card.
    clamped_active = min(max(0, active_line_index), len(lyric_lines) - 1)
    active_wrapped = wrap_text_to_width(draw_context, lyric_lines[clamped_active], font_active, usable_width - 52)[:4]
    line_height_active = 62
    card_padding_y = 26
    card_height = (len(active_wrapped) * line_height_active) + (card_padding_y * 2)

    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, horizontal_margin + usable_width, cursor_y + card_height],
        radius=18,
        fill=15,
    )
    inner_y = cursor_y + card_padding_y
    for active_line_part in active_wrapped:
        draw_context.text((horizontal_margin + 26, inner_y), active_line_part, font=font_active, fill=252)
        inner_y += line_height_active
    cursor_y += card_height + 34

    # Step 3: Render upcoming lines below the active card until vertical space runs out.
    for upcoming_index in range(clamped_active + 1, min(len(lyric_lines), clamped_active + 6)):
        upcoming_wrapped = wrap_text_to_width(draw_context, lyric_lines[upcoming_index], font_next, usable_width)[:2]
        needed_height = (len(upcoming_wrapped) * 48) + 20
        if cursor_y + needed_height > max_y:
            break
        fade_shade = 45 if upcoming_index == clamped_active + 1 else 95
        for upcoming_part in upcoming_wrapped:
            draw_context.text((horizontal_margin, cursor_y), upcoming_part, font=font_next, fill=fade_shade)
            cursor_y += 48
        cursor_y += 18

    return cursor_y


def render_leaderboard_frame(
    title: str,
    subtitle: str,
    source_label: str,
    entries: Iterable[dict[str, object]],
    updated_label: str,
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
) -> RenderedFrame:
    """Render a crisp 300 PPI e-ink leaderboard table with rank badges and deltas."""
    # Step 1: Initialize white e-ink canvas and header strip.
    canvas = Image.new("L", (screen_width, screen_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 56
    usable_width = screen_width - (horizontal_margin * 2)

    cursor_y = draw_header_bar(
        draw_context=draw_context,
        screen_width=screen_width,
        badge_text=f"LEADERBOARD  |  {source_label.upper()}",
        right_status_text=updated_label,
    )

    # Step 2: Render board title and subtitle cleanly.
    font_title = load_font(50, "bold")
    font_sub = load_font(28, "regular")
    safe_title = truncate_line_with_ellipsis(draw_context, title or "Leaderboard", font_title, usable_width)
    draw_context.text((horizontal_margin, cursor_y), safe_title, font=font_title, fill=0)
    cursor_y += 64

    safe_sub = truncate_line_with_ellipsis(draw_context, subtitle or "", font_sub, usable_width)
    if safe_sub:
        draw_context.text((horizontal_margin, cursor_y), safe_sub, font=font_sub, fill=90)
        cursor_y += 48

    draw_context.line([(horizontal_margin, cursor_y), (screen_width - horizontal_margin, cursor_y)], fill=190, width=2)
    cursor_y += 28

    # Step 3: Draw up to 9 rows with high-contrast rank pills, names, scores, and deltas.
    font_rank = load_font(30, "bold")
    font_name = load_font(32, "bold")
    font_detail = load_font(22, "regular")
    font_score = load_font(30, "mono")
    font_delta = load_font(22, "mono")

    normalized_entries = list(entries)[:9]
    if not normalized_entries:
        empty_font = load_font(34, "regular")
        draw_context.text((horizontal_margin, cursor_y + 40), "No leaderboard entries configured yet.", font=empty_font, fill=90)
    else:
        for row_position, entry_item in enumerate(normalized_entries):
            if cursor_y + 104 > screen_height - 76:
                break
            row_rank = int(entry_item.get("rank", row_position + 1))
            row_name = str(entry_item.get("name", "Unknown"))
            row_score = str(entry_item.get("score", "0"))
            row_delta = str(entry_item.get("delta", ""))
            row_subtitle = str(entry_item.get("subtitle", ""))

            row_height = 98
            is_leader = row_position == 0
            card_fill = 20 if is_leader else (244 if row_position % 2 == 0 else 255)
            border_color = 20 if is_leader else 210
            text_primary = 252 if is_leader else 10
            text_secondary = 200 if is_leader else 95

            draw_context.rounded_rectangle(
                [horizontal_margin, cursor_y, horizontal_margin + usable_width, cursor_y + row_height],
                radius=14,
                fill=card_fill,
                outline=border_color,
                width=2,
            )

            badge_fill = 250 if is_leader else 30
            badge_text_color = 15 if is_leader else 250
            draw_context.rounded_rectangle(
                [horizontal_margin + 18, cursor_y + 20, horizontal_margin + 86, cursor_y + 78],
                radius=10,
                fill=badge_fill,
            )
            rank_label = f"#{row_rank}"
            rank_box = draw_context.textbbox((0, 0), rank_label, font=font_rank)
            rank_x = horizontal_margin + 18 + ((68 - (rank_box[2] - rank_box[0])) // 2)
            draw_context.text((rank_x, cursor_y + 30), rank_label, font=font_rank, fill=badge_text_color)

            score_box = draw_context.textbbox((0, 0), row_score, font=font_score)
            score_width = score_box[2] - score_box[0]
            score_x = horizontal_margin + usable_width - 24 - score_width
            draw_context.text((score_x, cursor_y + 22), row_score, font=font_score, fill=text_primary)

            if row_delta:
                delta_box = draw_context.textbbox((0, 0), row_delta, font=font_delta)
                delta_x = horizontal_margin + usable_width - 24 - (delta_box[2] - delta_box[0])
                draw_context.text((delta_x, cursor_y + 60), row_delta, font=font_delta, fill=text_secondary)

            name_max_width = max(180, (score_x - 24) - (horizontal_margin + 108))
            safe_name = truncate_line_with_ellipsis(draw_context, row_name, font_name, name_max_width)
            draw_context.text((horizontal_margin + 108, cursor_y + 18), safe_name, font=font_name, fill=text_primary)

            if row_subtitle:
                safe_detail = truncate_line_with_ellipsis(draw_context, row_subtitle, font_detail, name_max_width)
                draw_context.text((horizontal_margin + 108, cursor_y + 58), safe_detail, font=font_detail, fill=text_secondary)

            cursor_y += row_height + 14

    encoded_png = encode_grayscale_png(canvas)
    return RenderedFrame(
        png_bytes=encoded_png,
        content_hash=compute_bytes_hash(encoded_png),
        width=screen_width,
        height=screen_height,
        recommended_poll_ms=15000,
        full_refresh_recommended=True,
    )


def render_hosted_image_frame(
    image_path: Path,
    fit_mode: Literal["contain", "cover"] = "contain",
    dither_enabled: bool = True,
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
) -> RenderedFrame:
    """Convert any user-uploaded PNG/JPG/WebP into a crisp 1072x1448 e-ink PNG."""
    # Step 1: Open source image and flatten transparency onto clean white paper background.
    with Image.open(image_path) as source_image:
        normalized_image = ImageOps.exif_transpose(source_image)
        if normalized_image.mode in ("RGBA", "LA") or ("transparency" in normalized_image.info):
            rgba_image = normalized_image.convert("RGBA")
            white_backdrop = Image.new("RGBA", rgba_image.size, (255, 255, 255, 255))
            composited_image = Image.alpha_composite(white_backdrop, rgba_image).convert("L")
        else:
            composited_image = normalized_image.convert("L")

    # Step 2: Fit to exact Kindle PW3 screen dimensions preserving aspect ratio.
    if fit_mode == "cover":
        fitted_canvas = ImageOps.fit(
            composited_image,
            (screen_width, screen_height),
            method=Image.Resampling.LANCZOS,
        )
    else:
        contained_image = ImageOps.contain(
            composited_image,
            (screen_width, screen_height),
            method=Image.Resampling.LANCZOS,
        )
        fitted_canvas = Image.new("L", (screen_width, screen_height), 255)
        paste_x = (screen_width - contained_image.width) // 2
        paste_y = (screen_height - contained_image.height) // 2
        fitted_canvas.paste(contained_image, (paste_x, paste_y))

    # Step 3: Boost contrast slightly and optionally apply Floyd-Steinberg 16-shade e-ink dither.
    fitted_canvas = ImageEnhance.Contrast(fitted_canvas).enhance(1.08)
    if dither_enabled:
        palette_16 = [int(round(shade * 255 / 15)) for shade in range(16)]
        palette_image = Image.new("P", (1, 1))
        flat_palette: list[int] = []
        for gray_value in palette_16:
            flat_palette.extend([gray_value, gray_value, gray_value])
        flat_palette.extend([0] * (768 - len(flat_palette)))
        palette_image.putpalette(flat_palette)
        fitted_canvas = fitted_canvas.convert("RGB").quantize(palette=palette_image, dither=Image.Dither.FLOYDSTEINBERG).convert("L")

    encoded_png = encode_grayscale_png(fitted_canvas)
    return RenderedFrame(
        png_bytes=encoded_png,
        content_hash=compute_bytes_hash(encoded_png),
        width=screen_width,
        height=screen_height,
        recommended_poll_ms=8000,
        full_refresh_recommended=True,
    )


def render_placeholder_frame(
    mode_name: str,
    headline: str,
    instruction_text: str,
    server_url: str,
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
) -> RenderedFrame:
    """Render a clean informative placeholder frame when a mode has no uploaded content yet."""
    canvas = Image.new("L", (screen_width, screen_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 56
    usable_width = screen_width - (horizontal_margin * 2)

    cursor_y = draw_header_bar(
        draw_context=draw_context,
        screen_width=screen_width,
        badge_text=f"KINDLE DESK HUB  |  {mode_name.upper()}",
        right_status_text="READY",
    )

    font_title = load_font(54, "bold")
    font_body = load_font(34, "regular")
    font_mono = load_font(28, "mono")

    for line_part in wrap_text_to_width(draw_context, headline, font_title, usable_width):
        draw_context.text((horizontal_margin, cursor_y + 40), line_part, font=font_title, fill=10)
        cursor_y += 68

    cursor_y += 50
    for body_part in wrap_text_to_width(draw_context, instruction_text, font_body, usable_width):
        draw_context.text((horizontal_margin, cursor_y), body_part, font=font_body, fill=75)
        cursor_y += 48

    cursor_y += 48
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, horizontal_margin + usable_width, cursor_y + 92],
        radius=14,
        fill=242,
        outline=180,
        width=2,
    )
    safe_url = truncate_line_with_ellipsis(draw_context, server_url, font_mono, usable_width - 40)
    draw_context.text((horizontal_margin + 20, cursor_y + 28), safe_url, font=font_mono, fill=15)

    encoded_png = encode_grayscale_png(canvas)
    return RenderedFrame(
        png_bytes=encoded_png,
        content_hash=compute_bytes_hash(encoded_png),
        width=screen_width,
        height=screen_height,
        recommended_poll_ms=5000,
        full_refresh_recommended=True,
    )
