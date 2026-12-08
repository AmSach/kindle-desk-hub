"""E-Ink canvas renderer tuned for Kindle Paperwhite 3 (1072x1448, 300 PPI).

Supports both portrait (1072x1448) and landscape (1448x1072 rotated cleanly onto
the 1072x1448 hardware framebuffer) layouts, live clock display, and deterministic hashing.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Literal

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps

DEFAULT_WIDTH = 1072
DEFAULT_HEIGHT = 1448

OrientationMode = Literal["portrait", "landscape_right", "landscape_left"]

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
    """Container holding hardware-ready PNG bytes, upright preview bytes, and delta hash."""

    png_bytes: bytes
    preview_png_bytes: bytes
    content_hash: str
    width: int
    height: int
    preview_width: int
    preview_height: int
    recommended_poll_ms: int
    full_refresh_recommended: bool


def resolve_canvas_dimensions(
    screen_width: int,
    screen_height: int,
    orientation: OrientationMode,
) -> tuple[int, int]:
    """Return upright (canvas_width, canvas_height) for portrait or landscape drawing."""
    if orientation == "portrait":
        return screen_width, screen_height
    return screen_height, screen_width


def rotate_for_kindle_hardware(canvas: Image.Image, orientation: OrientationMode) -> Image.Image:
    """Rotate an upright landscape canvas so it aligns onto the 1072x1448 framebuffer."""
    # Step 1: Portrait canvases already match native framebuffer orientation.
    if orientation == "portrait":
        return canvas
    # Step 2: USB-on-right rotates 90 deg clockwise; USB-on-left rotates 90 deg counter-clockwise.
    if orientation == "landscape_right":
        return canvas.transpose(Image.Transpose.ROTATE_270)
    return canvas.transpose(Image.Transpose.ROTATE_90)


def build_frame_pair(
    upright_canvas: Image.Image,
    orientation: OrientationMode,
    delta_signature: bytes | None,
    recommended_poll_ms: int,
    full_refresh_recommended: bool,
) -> RenderedFrame:
    """Encode both upright preview PNG and Kindle hardware-oriented PNG bytes."""
    upright_gray = upright_canvas.convert("L")
    preview_png = encode_grayscale_png(upright_gray)
    hardware_gray = rotate_for_kindle_hardware(upright_gray, orientation)
    hardware_png = encode_grayscale_png(hardware_gray) if orientation != "portrait" else preview_png
    hash_input = delta_signature if delta_signature is not None else hardware_png
    return RenderedFrame(
        png_bytes=hardware_png,
        preview_png_bytes=preview_png,
        content_hash=compute_bytes_hash(hash_input),
        width=hardware_gray.width,
        height=hardware_gray.height,
        preview_width=upright_gray.width,
        preview_height=upright_gray.height,
        recommended_poll_ms=recommended_poll_ms,
        full_refresh_recommended=full_refresh_recommended,
    )


def format_current_clock(clock_24h: bool = False, now_dt: datetime | None = None) -> str:
    """Format current local wall-clock time for crisp e-ink header display."""
    current_dt = now_dt or datetime.now()
    if clock_24h:
        return current_dt.strftime("%H:%M")
    return current_dt.strftime("%I:%M %p").lstrip("0")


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
    canvas_width: int,
    badge_text: str,
    right_status_text: str,
    compact_vertical: bool = False,
) -> int:
    """Draw a high-contrast header strip and return the y-offset below the divider."""
    # Step 1: Render black badge pill on the top-left and crisp status/clock on the right.
    font_badge = load_font(24, "bold")
    font_meta = load_font(26, "bold")
    horizontal_margin = 56
    top_margin = 34 if compact_vertical else 48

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

    # Step 2: Right-align clock and status indicator text vertically centered with badge.
    status_box = draw_context.textbbox((0, 0), right_status_text, font=font_meta)
    status_width = status_box[2] - status_box[0]
    status_height = status_box[3] - status_box[1]
    status_y = top_margin + ((badge_height - status_height) // 2) - status_box[1]
    draw_context.text(
        (canvas_width - horizontal_margin - status_width, status_y),
        right_status_text,
        font=font_meta,
        fill=25,
    )

    # Step 3: Draw crisp 2px horizontal hairline rule.
    divider_y = top_margin + badge_height + (16 if compact_vertical else 24)
    draw_context.line([(horizontal_margin, divider_y), (canvas_width - horizontal_margin, divider_y)], fill=180, width=2)
    return divider_y + (20 if compact_vertical else 28)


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
    orientation: OrientationMode = "portrait",
    current_time_text: str | None = None,
    clock_24h: bool = False,
) -> RenderedFrame:
    """Render an e-ink optimized live Spotify lyrics display with live current clock."""
    # Step 1: Resolve portrait or landscape drawing dimensions and format current local clock.
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    is_landscape = orientation != "portrait"
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 56
    usable_width = canvas_width - (horizontal_margin * 2)

    clock_label = current_time_text or format_current_clock(clock_24h=clock_24h)
    playback_badge = "PLAYING" if is_playing else "PAUSED"
    right_header = f"{clock_label}   |   {lyrics_source.upper()}"

    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text=f"SPOTIFY  {playback_badge}",
        right_status_text=right_header,
        compact_vertical=is_landscape,
    )

    # Step 2: Render track title, artist/album subtitle, and playback progress bar.
    font_title = load_font(46 if is_landscape else 52, "bold")
    font_artist = load_font(28 if is_landscape else 32, "regular")
    font_mono = load_font(22 if is_landscape else 24, "mono")

    safe_title = truncate_line_with_ellipsis(draw_context, track_title or "No Track Active", font_title, usable_width)
    draw_context.text((horizontal_margin, cursor_y), safe_title, font=font_title, fill=0)
    cursor_y += 56 if is_landscape else 66

    subtitle_raw = artist_name if not album_name else f"{artist_name}  |  {album_name}"
    safe_subtitle = truncate_line_with_ellipsis(draw_context, subtitle_raw or "Connect Spotify or enable Demo", font_artist, usable_width)
    draw_context.text((horizontal_margin, cursor_y), safe_subtitle, font=font_artist, fill=85)
    cursor_y += 42 if is_landscape else 50

    clamped_duration = max(duration_ms, 1)
    progress_ratio = min(1.0, max(0.0, progress_ms / clamped_duration))
    bar_height = 10
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, canvas_width - horizontal_margin, cursor_y + bar_height],
        radius=5,
        fill=220,
    )
    filled_width = max(12, int(usable_width * progress_ratio))
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, horizontal_margin + filled_width, cursor_y + bar_height],
        radius=5,
        fill=10,
    )
    cursor_y += 18 if is_landscape else 22

    time_left = format_milliseconds(progress_ms)
    time_right = format_milliseconds(duration_ms)
    draw_context.text((horizontal_margin, cursor_y), time_left, font=font_mono, fill=70)
    right_box = draw_context.textbbox((0, 0), time_right, font=font_mono)
    draw_context.text((canvas_width - horizontal_margin - (right_box[2] - right_box[0]), cursor_y), time_right, font=font_mono, fill=70)
    cursor_y += 38 if is_landscape else 46

    draw_context.line([(horizontal_margin, cursor_y), (canvas_width - horizontal_margin, cursor_y)], fill=200, width=2)
    cursor_y += 28 if is_landscape else 42

    # Step 3: Draw synced lyric window adapted cleanly for portrait or landscape height.
    if not lyric_lines:
        empty_message = status_notice or "Waiting for active Spotify playback or synced lyrics."
        font_notice = load_font(36, "regular")
        for wrapped_line in wrap_text_to_width(draw_context, empty_message, font_notice, usable_width):
            draw_context.text((horizontal_margin, cursor_y), wrapped_line, font=font_notice, fill=70)
            cursor_y += 50
    else:
        _draw_lyrics_window(
            draw_context=draw_context,
            lyric_lines=lyric_lines,
            active_line_index=active_line_index,
            start_y=cursor_y,
            horizontal_margin=horizontal_margin,
            usable_width=usable_width,
            max_y=canvas_height - 76,
            is_landscape=is_landscape,
        )

    # Step 4: Render subtle footer note at the bottom edge.
    footer_text = status_notice or f"{clock_label}  |  Kindle PW3 Wireless Hub  |  Swipe down from top to exit"
    footer_font = load_font(20 if is_landscape else 22, "mono")
    safe_footer = truncate_line_with_ellipsis(draw_context, footer_text, footer_font, usable_width)
    draw_context.text((horizontal_margin, canvas_height - 46), safe_footer, font=footer_font, fill=120)

    # Step 5: Hash song + active lyric index + minute clock + orientation to avoid noisy flashes.
    delta_signature = (
        f"spotify|{orientation}|{clock_label}|{track_title}|{artist_name}|{is_playing}|{active_line_index}|{status_notice}"
    ).encode("utf-8")
    return build_frame_pair(
        upright_canvas=canvas,
        orientation=orientation,
        delta_signature=delta_signature,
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
    is_landscape: bool = False,
) -> int:
    """Render previous, highlighted active, and upcoming lyric lines cleanly without overlap."""
    font_prev = load_font(32 if is_landscape else 36, "regular")
    font_active = load_font(44 if is_landscape else 48, "bold")
    font_next = load_font(32 if is_landscape else 36, "regular")
    cursor_y = start_y

    # Step 1: Render one muted context line before the active lyric if available.
    if active_line_index > 0:
        previous_line = lyric_lines[active_line_index - 1]
        for wrapped_line in wrap_text_to_width(draw_context, previous_line, font_prev, usable_width)[:2]:
            draw_context.text((horizontal_margin, cursor_y), wrapped_line, font=font_prev, fill=145)
            cursor_y += 42 if is_landscape else 48
        cursor_y += 14 if is_landscape else 22

    # Step 2: Render the active line inside a solid high-contrast dark card.
    clamped_active = min(max(0, active_line_index), len(lyric_lines) - 1)
    active_wrapped = wrap_text_to_width(draw_context, lyric_lines[clamped_active], font_active, usable_width - 52)[:3]
    line_height_active = 56 if is_landscape else 62
    card_padding_y = 20 if is_landscape else 26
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
    cursor_y += card_height + (22 if is_landscape else 34)

    # Step 3: Render upcoming lines below the active card until vertical space runs out.
    line_step = 42 if is_landscape else 48
    for upcoming_index in range(clamped_active + 1, min(len(lyric_lines), clamped_active + 6)):
        upcoming_wrapped = wrap_text_to_width(draw_context, lyric_lines[upcoming_index], font_next, usable_width)[:2]
        needed_height = (len(upcoming_wrapped) * line_step) + 14
        if cursor_y + needed_height > max_y:
            break
        fade_shade = 45 if upcoming_index == clamped_active + 1 else 95
        for upcoming_part in upcoming_wrapped:
            draw_context.text((horizontal_margin, cursor_y), upcoming_part, font=font_next, fill=fade_shade)
            cursor_y += line_step
        cursor_y += 12 if is_landscape else 18

    return cursor_y


def render_table_clock_frame(
    now_playing_summary: str = "",
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
    orientation: OrientationMode = "portrait",
    now_dt: datetime | None = None,
    clock_24h: bool = False,
) -> RenderedFrame:
    """Render an oversized high-contrast desk table clock in portrait or landscape."""
    # Step 1: Resolve upright canvas dimensions and format crisp time/date strings.
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    is_landscape = orientation != "portrait"
    current_dt = now_dt or datetime.now()
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 64
    usable_width = canvas_width - (horizontal_margin * 2)

    if clock_24h:
        time_main = current_dt.strftime("%H:%M")
        meridiem_label = "24H"
    else:
        time_main = current_dt.strftime("%I:%M").lstrip("0")
        meridiem_label = current_dt.strftime("%p")

    date_headline = current_dt.strftime("%A, %B %d, %Y")
    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text="TABLE CLOCK",
        right_status_text=meridiem_label,
        compact_vertical=is_landscape,
    )

    # Step 2: Center oversized digital clock numerals horizontally and vertically.
    clock_font_size = 300 if is_landscape else 250
    font_clock = load_font(clock_font_size, "bold")
    font_date = load_font(44 if is_landscape else 42, "regular")
    font_footer = load_font(26 if is_landscape else 28, "mono")

    clock_box = draw_context.textbbox((0, 0), time_main, font=font_clock)
    clock_width = clock_box[2] - clock_box[0]
    clock_height = clock_box[3] - clock_box[1]
    clock_x = ((canvas_width - clock_width) // 2) - clock_box[0]
    available_mid_height = (canvas_height - 130) - cursor_y
    clock_y = cursor_y + max(20, (available_mid_height - clock_height - 110) // 2) - clock_box[1]
    draw_context.text((clock_x, clock_y), time_main, font=font_clock, fill=10)

    # Step 3: Draw full weekday and date centered directly beneath the clock.
    date_y = clock_y + clock_box[1] + clock_height + 46
    date_box = draw_context.textbbox((0, 0), date_headline, font=font_date)
    date_x = (canvas_width - (date_box[2] - date_box[0])) // 2
    draw_context.text((date_x, date_y), date_headline, font=font_date, fill=75)

    # Step 4: Render subtle divider and optional bottom Now Playing or status line.
    footer_y = canvas_height - 76
    draw_context.line([(horizontal_margin, footer_y - 20), (canvas_width - horizontal_margin, footer_y - 20)], fill=200, width=2)
    footer_text = now_playing_summary or "Kindle Paperwhite 3  |  Swipe down from top to exit"
    safe_footer = truncate_line_with_ellipsis(draw_context, footer_text, font_footer, usable_width)
    footer_box = draw_context.textbbox((0, 0), safe_footer, font=font_footer)
    footer_x = (canvas_width - (footer_box[2] - footer_box[0])) // 2
    draw_context.text((footer_x, footer_y), safe_footer, font=font_footer, fill=95)

    # Step 5: Hash minute-level clock + orientation + ticker so Kindle updates cleanly once a minute.
    delta_signature = f"clock|{orientation}|{clock_24h}|{time_main}|{meridiem_label}|{date_headline}|{now_playing_summary}".encode("utf-8")
    return build_frame_pair(
        upright_canvas=canvas,
        orientation=orientation,
        delta_signature=delta_signature,
        recommended_poll_ms=5000,
        full_refresh_recommended=False,
    )


def render_leaderboard_frame(
    title: str,
    subtitle: str,
    source_label: str,
    entries: Iterable[dict[str, object]],
    updated_label: str,
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
    orientation: OrientationMode = "portrait",
) -> RenderedFrame:
    """Render a crisp 300 PPI e-ink leaderboard table in portrait or landscape."""
    # Step 1: Initialize upright canvas for chosen orientation and header strip.
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    is_landscape = orientation != "portrait"
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 56
    usable_width = canvas_width - (horizontal_margin * 2)

    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text=f"LEADERBOARD  |  {source_label.upper()}",
        right_status_text=updated_label,
        compact_vertical=is_landscape,
    )

    # Step 2: Render board title and subtitle cleanly.
    font_title = load_font(44 if is_landscape else 50, "bold")
    font_sub = load_font(26 if is_landscape else 28, "regular")
    safe_title = truncate_line_with_ellipsis(draw_context, title or "Leaderboard", font_title, usable_width)
    draw_context.text((horizontal_margin, cursor_y), safe_title, font=font_title, fill=0)
    cursor_y += 54 if is_landscape else 64

    safe_sub = truncate_line_with_ellipsis(draw_context, subtitle or "", font_sub, usable_width)
    if safe_sub:
        draw_context.text((horizontal_margin, cursor_y), safe_sub, font=font_sub, fill=90)
        cursor_y += 38 if is_landscape else 48

    draw_context.line([(horizontal_margin, cursor_y), (canvas_width - horizontal_margin, cursor_y)], fill=190, width=2)
    cursor_y += 20 if is_landscape else 28

    # Step 3: Draw rows fitting comfortably inside canvas height without clipping.
    normalized_entries = list(entries)[:9]
    if not normalized_entries:
        empty_font = load_font(34, "regular")
        draw_context.text((horizontal_margin, cursor_y + 40), "No leaderboard entries configured yet.", font=empty_font, fill=90)
    else:
        _draw_leaderboard_rows(
            draw_context=draw_context,
            entries=normalized_entries,
            start_y=cursor_y,
            horizontal_margin=horizontal_margin,
            usable_width=usable_width,
            max_y=canvas_height - 40,
            is_landscape=is_landscape,
        )

    return build_frame_pair(
        upright_canvas=canvas,
        orientation=orientation,
        delta_signature=None,
        recommended_poll_ms=15000,
        full_refresh_recommended=True,
    )


def _draw_leaderboard_rows(
    draw_context: ImageDraw.ImageDraw,
    entries: list[dict[str, object]],
    start_y: int,
    horizontal_margin: int,
    usable_width: int,
    max_y: int,
    is_landscape: bool,
) -> None:
    """Draw structured leaderboard cards stopping cleanly before bottom boundary."""
    font_rank = load_font(28 if is_landscape else 30, "bold")
    font_name = load_font(30 if is_landscape else 32, "bold")
    font_detail = load_font(21 if is_landscape else 22, "regular")
    font_score = load_font(28 if is_landscape else 30, "mono")
    font_delta = load_font(21 if is_landscape else 22, "mono")
    row_height = 88 if is_landscape else 98
    row_gap = 12 if is_landscape else 14
    cursor_y = start_y

    for row_position, entry_item in enumerate(entries):
        if cursor_y + row_height > max_y:
            break
        row_rank = int(entry_item.get("rank", row_position + 1))
        row_name = str(entry_item.get("name", "Unknown"))
        row_score = str(entry_item.get("score", "0"))
        row_delta = str(entry_item.get("delta", ""))
        row_subtitle = str(entry_item.get("subtitle", ""))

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
            [horizontal_margin + 18, cursor_y + 16, horizontal_margin + 86, cursor_y + row_height - 16],
            radius=10,
            fill=badge_fill,
        )
        rank_label = f"#{row_rank}"
        rank_box = draw_context.textbbox((0, 0), rank_label, font=font_rank)
        rank_x = horizontal_margin + 18 + ((68 - (rank_box[2] - rank_box[0])) // 2)
        draw_context.text((rank_x, cursor_y + ((row_height - (rank_box[3] - rank_box[1])) // 2) - rank_box[1]), rank_label, font=font_rank, fill=badge_text_color)

        score_box = draw_context.textbbox((0, 0), row_score, font=font_score)
        score_width = score_box[2] - score_box[0]
        score_x = horizontal_margin + usable_width - 24 - score_width
        draw_context.text((score_x, cursor_y + 16), row_score, font=font_score, fill=text_primary)

        if row_delta:
            delta_box = draw_context.textbbox((0, 0), row_delta, font=font_delta)
            delta_x = horizontal_margin + usable_width - 24 - (delta_box[2] - delta_box[0])
            draw_context.text((delta_x, cursor_y + row_height - 36), row_delta, font=font_delta, fill=text_secondary)

        name_max_width = max(180, (score_x - 24) - (horizontal_margin + 108))
        safe_name = truncate_line_with_ellipsis(draw_context, row_name, font_name, name_max_width)
        draw_context.text((horizontal_margin + 108, cursor_y + 14), safe_name, font=font_name, fill=text_primary)

        if row_subtitle:
            safe_detail = truncate_line_with_ellipsis(draw_context, row_subtitle, font_detail, name_max_width)
            draw_context.text((horizontal_margin + 108, cursor_y + row_height - 36), safe_detail, font=font_detail, fill=text_secondary)

        cursor_y += row_height + row_gap


def render_hosted_image_frame(
    image_path: Path,
    fit_mode: Literal["contain", "cover"] = "contain",
    dither_enabled: bool = True,
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
    orientation: OrientationMode = "portrait",
) -> RenderedFrame:
    """Convert any user-uploaded PNG/JPG/WebP into portrait or landscape e-ink PNG."""
    # Step 1: Open source image and flatten transparency onto clean white paper background.
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    with Image.open(image_path) as source_image:
        normalized_image = ImageOps.exif_transpose(source_image)
        if normalized_image.mode in ("RGBA", "LA") or ("transparency" in normalized_image.info):
            rgba_image = normalized_image.convert("RGBA")
            white_backdrop = Image.new("RGBA", rgba_image.size, (255, 255, 255, 255))
            composited_image = Image.alpha_composite(white_backdrop, rgba_image).convert("L")
        else:
            composited_image = normalized_image.convert("L")

    # Step 2: Fit to upright portrait or landscape target canvas preserving aspect ratio.
    if fit_mode == "cover":
        fitted_canvas = ImageOps.fit(
            composited_image,
            (canvas_width, canvas_height),
            method=Image.Resampling.LANCZOS,
        )
    else:
        contained_image = ImageOps.contain(
            composited_image,
            (canvas_width, canvas_height),
            method=Image.Resampling.LANCZOS,
        )
        fitted_canvas = Image.new("L", (canvas_width, canvas_height), 255)
        paste_x = (canvas_width - contained_image.width) // 2
        paste_y = (canvas_height - contained_image.height) // 2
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

    return build_frame_pair(
        upright_canvas=fitted_canvas,
        orientation=orientation,
        delta_signature=None,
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
    orientation: OrientationMode = "portrait",
) -> RenderedFrame:
    """Render a clean informative placeholder frame when a mode has no uploaded content yet."""
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 56
    usable_width = canvas_width - (horizontal_margin * 2)

    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text=f"KINDLE DESK HUB  |  {mode_name.upper()}",
        right_status_text=format_current_clock(),
        compact_vertical=(orientation != "portrait"),
    )

    font_title = load_font(48 if orientation != "portrait" else 54, "bold")
    font_body = load_font(30 if orientation != "portrait" else 34, "regular")
    font_mono = load_font(26 if orientation != "portrait" else 28, "mono")

    for line_part in wrap_text_to_width(draw_context, headline, font_title, usable_width):
        draw_context.text((horizontal_margin, cursor_y + 30), line_part, font=font_title, fill=10)
        cursor_y += 62

    cursor_y += 40
    for body_part in wrap_text_to_width(draw_context, instruction_text, font_body, usable_width):
        draw_context.text((horizontal_margin, cursor_y), body_part, font=font_body, fill=75)
        cursor_y += 44

    cursor_y += 38
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, horizontal_margin + usable_width, cursor_y + 88],
        radius=14,
        fill=242,
        outline=180,
        width=2,
    )
    safe_url = truncate_line_with_ellipsis(draw_context, server_url, font_mono, usable_width - 40)
    draw_context.text((horizontal_margin + 20, cursor_y + 26), safe_url, font=font_mono, fill=15)

    return build_frame_pair(
        upright_canvas=canvas,
        orientation=orientation,
        delta_signature=None,
        recommended_poll_ms=5000,
        full_refresh_recommended=True,
    )
