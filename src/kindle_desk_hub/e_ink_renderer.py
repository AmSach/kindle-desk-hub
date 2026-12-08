"""E-Ink canvas renderer tuned for Kindle Paperwhite 3 (1072x1448, 300 PPI).

Renders high-contrast editorial typography (Georgia Serif, Dubai Sans, Cascadia Mono),
dithered album art sleeves, obsidian mastheads, and vertically + horizontally centered
paged lyric stanzas that minimize e-ink flashes and ghosting.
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
FontVariant = Literal["regular", "bold", "mono", "serif", "serif_bold", "serif_italic", "clock"]

FONT_CANDIDATES: dict[FontVariant, tuple[Path, ...]] = {
    "regular": (
        Path("C:/Windows/Fonts/DUBAI-REGULAR.TTF"),
        Path("C:/Windows/Fonts/HPSimplified_Rg.ttf"),
        Path("C:/Windows/Fonts/trebuc.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ),
    "bold": (
        Path("C:/Windows/Fonts/DUBAI-BOLD.TTF"),
        Path("C:/Windows/Fonts/DUBAI-MEDIUM.TTF"),
        Path("C:/Windows/Fonts/trebucbd.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ),
    "mono": (
        Path("C:/Windows/Fonts/CascadiaMono.ttf"),
        Path("C:/Windows/Fonts/consola.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
    ),
    "serif": (
        Path("C:/Windows/Fonts/georgia.ttf"),
        Path("C:/Windows/Fonts/GARA.TTF"),
        Path("C:/Windows/Fonts/pala.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"),
    ),
    "serif_bold": (
        Path("C:/Windows/Fonts/georgiab.ttf"),
        Path("C:/Windows/Fonts/GARABD.TTF"),
        Path("C:/Windows/Fonts/palab.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
    ),
    "serif_italic": (
        Path("C:/Windows/Fonts/georgiai.ttf"),
        Path("C:/Windows/Fonts/GARAIT.TTF"),
        Path("C:/Windows/Fonts/palai.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf"),
    ),
    "clock": (
        Path("C:/Windows/Fonts/georgiab.ttf"),
        Path("C:/Windows/Fonts/BOD_B.TTF"),
        Path("C:/Windows/Fonts/DUBAI-BOLD.TTF"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
    ),
}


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


@dataclass(frozen=True)
class _MeasuredStanzaItem:
    """Measured geometry for a single wrapped lyric item inside a centered stanza."""

    global_index: int
    is_active: bool
    is_past: bool
    wrapped_lines: list[str]
    font_face: ImageFont.FreeTypeFont | ImageFont.ImageFont
    line_step_px: int
    item_height_px: int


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
    if orientation == "portrait":
        return canvas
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


def load_font(size_px: int, variant: FontVariant = "regular") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Resolve the first available TrueType font on the host OS."""
    for font_path in FONT_CANDIDATES[variant]:
        if font_path.is_file():
            try:
                return ImageFont.truetype(str(font_path), size=size_px)
            except OSError:
                continue
    return ImageFont.load_default()


def wrap_text_to_width(
    draw_context: ImageDraw.ImageDraw,
    raw_text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_pixel_width: int,
) -> list[str]:
    """Wrap text cleanly at word boundaries to fit within max_pixel_width."""
    cleaned_words = raw_text.strip().split()
    if not cleaned_words:
        return []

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
    normalized = " ".join(raw_text.strip().split())
    full_box = draw_context.textbbox((0, 0), normalized, font=font)
    if (full_box[2] - full_box[0]) <= max_pixel_width:
        return normalized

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


def _quantize_16_shade_dither(grayscale_image: Image.Image) -> Image.Image:
    """Convert an 8-bit grayscale cover into crisp 16-level Floyd-Steinberg e-ink dither."""
    palette_16 = [int(round(shade * 255 / 15)) for shade in range(16)]
    palette_image = Image.new("P", (1, 1))
    flat_palette: list[int] = []
    for gray_value in palette_16:
        flat_palette.extend([gray_value, gray_value, gray_value])
    flat_palette.extend([0] * (768 - len(flat_palette)))
    palette_image.putpalette(flat_palette)
    return grayscale_image.convert("RGB").quantize(palette=palette_image, dither=Image.Dither.FLOYDSTEINBERG).convert("L")


def _paste_cover_or_vinyl_tile(
    canvas: Image.Image,
    draw_context: ImageDraw.ImageDraw,
    tile_x: int,
    tile_y: int,
    tile_size: int,
    cover_image_bytes: bytes | None,
) -> None:
    """Render Floyd-Steinberg dithered album art or a sleek vinyl disc sleeve inside tile."""
    # Step 1: Draw crisp double-bordered square matte backing.
    draw_context.rounded_rectangle(
        [tile_x - 3, tile_y - 3, tile_x + tile_size + 3, tile_y + tile_size + 3],
        radius=14,
        fill=255,
        outline=30,
        width=2,
    )

    if cover_image_bytes:
        try:
            with Image.open(io.BytesIO(cover_image_bytes)) as raw_cover:
                square_cover = ImageOps.fit(
                    ImageOps.exif_transpose(raw_cover).convert("L"),
                    (tile_size, tile_size),
                    method=Image.Resampling.LANCZOS,
                )
            boosted = ImageEnhance.Contrast(square_cover).enhance(1.12)
            dithered = _quantize_16_shade_dither(boosted)
            canvas.paste(dithered, (tile_x, tile_y))
            draw_context.rectangle([tile_x, tile_y, tile_x + tile_size, tile_y + tile_size], outline=25, width=2)
            return
        except Exception:
            pass

    # Step 2: Draw minimalist vinyl sleeve emblem when no album thumbnail is available.
    draw_context.rounded_rectangle([tile_x, tile_y, tile_x + tile_size, tile_y + tile_size], radius=10, fill=24)
    center_x = tile_x + (tile_size // 2)
    center_y = tile_y + (tile_size // 2)
    outer_r = int(tile_size * 0.42)
    draw_context.ellipse([center_x - outer_r, center_y - outer_r, center_x + outer_r, center_y + outer_r], fill=12, outline=95, width=2)
    mid_r = int(tile_size * 0.31)
    draw_context.ellipse([center_x - mid_r, center_y - mid_r, center_x + mid_r, center_y + mid_r], outline=75, width=1)
    label_r = int(tile_size * 0.16)
    draw_context.ellipse([center_x - label_r, center_y - label_r, center_x + label_r, center_y + label_r], fill=242, outline=20, width=2)
    spindle_r = 5
    draw_context.ellipse([center_x - spindle_r, center_y - spindle_r, center_x + spindle_r, center_y + spindle_r], fill=15)


def draw_header_bar(
    draw_context: ImageDraw.ImageDraw,
    canvas_width: int,
    badge_text: str,
    right_status_text: str,
    compact_vertical: bool = False,
) -> int:
    """Draw a sleek obsidian masthead band across the top and return y-offset below it."""
    # Step 1: Anchor top edge with a crisp rounded dark ink bar.
    horizontal_margin = 44 if compact_vertical else 48
    top_margin = 26 if compact_vertical else 34
    bar_height = 68 if compact_vertical else 78
    bar_right = canvas_width - horizontal_margin

    draw_context.rounded_rectangle(
        [horizontal_margin, top_margin, bar_right, top_margin + bar_height],
        radius=16,
        fill=18,
    )

    # Step 2: Place high-contrast white left pill and secondary descriptor cleanly inside masthead.
    font_pill = load_font(22 if compact_vertical else 24, "mono")
    font_meta = load_font(32 if compact_vertical else 36, "serif_bold")
    left_parts = [part.strip() for part in badge_text.split("|", 1)]
    pill_label = left_parts[0]
    pill_box = draw_context.textbbox((0, 0), pill_label, font=font_pill)
    pill_text_h = pill_box[3] - pill_box[1]
    pill_w = (pill_box[2] - pill_box[0]) + 30
    pill_h = pill_text_h + 18
    pill_x = horizontal_margin + 16
    pill_y = top_margin + ((bar_height - pill_h) // 2)
    draw_context.rounded_rectangle([pill_x, pill_y, pill_x + pill_w, pill_y + pill_h], radius=10, fill=250)
    draw_context.text((pill_x + 15, pill_y + 9 - pill_box[1]), pill_label, font=font_pill, fill=15)

    if len(left_parts) > 1 and left_parts[1]:
        sub_label = left_parts[1]
        sub_box = draw_context.textbbox((0, 0), sub_label, font=font_pill)
        sub_y = top_margin + ((bar_height - (sub_box[3] - sub_box[1])) // 2) - sub_box[1]
        draw_context.text((pill_x + pill_w + 18, sub_y), sub_label, font=font_pill, fill=210)

    # Step 3: Right-align clock and live status cleanly inside the masthead band.
    status_box = draw_context.textbbox((0, 0), right_status_text, font=font_meta)
    status_w = status_box[2] - status_box[0]
    status_h = status_box[3] - status_box[1]
    status_y = top_margin + ((bar_height - status_h) // 2) - status_box[1]
    draw_context.text((bar_right - 22 - status_w, status_y), right_status_text, font=font_meta, fill=252)

    return top_margin + bar_height + (16 if compact_vertical else 20)


def _draw_track_hero_card(
    canvas: Image.Image,
    draw_context: ImageDraw.ImageDraw,
    cursor_y: int,
    horizontal_margin: int,
    usable_width: int,
    is_landscape: bool,
    track_title: str,
    artist_name: str,
    album_name: str,
    track_extra_meta: str,
    progress_ms: int,
    duration_ms: int,
    page_tag: str,
    cover_image_bytes: bytes | None,
) -> int:
    """Draw framed hero strip featuring dithered album art, metadata, and knobbed scrubber."""
    card_height = 178 if is_landscape else 204
    card_right = horizontal_margin + usable_width
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, card_right, cursor_y + card_height],
        radius=18,
        fill=247,
        outline=195,
        width=2,
    )

    tile_size = 138 if is_landscape else 156
    tile_x = horizontal_margin + 20
    tile_y = cursor_y + ((card_height - tile_size) // 2)
    _paste_cover_or_vinyl_tile(
        canvas=canvas,
        draw_context=draw_context,
        tile_x=tile_x,
        tile_y=tile_y,
        tile_size=tile_size,
        cover_image_bytes=cover_image_bytes,
    )

    text_left = tile_x + tile_size + 28
    text_width = max(240, (card_right - 24) - text_left)
    text_cursor_y = cursor_y + (16 if is_landscape else 20)

    title_size = (40 if len(track_title) > 24 else 44) if is_landscape else (40 if len(track_title) > 24 else 48)
    font_title = load_font(title_size, "serif_bold")
    font_artist = load_font(28 if is_landscape else 30, "serif_italic")
    font_meta = load_font(20 if is_landscape else 21, "mono")

    safe_title = truncate_line_with_ellipsis(draw_context, track_title or "No Track Active", font_title, text_width)
    draw_context.text((text_left, text_cursor_y), safe_title, font=font_title, fill=10)
    text_cursor_y += 50 if is_landscape else 56

    subtitle_raw = artist_name if not album_name else f"{artist_name}   |   {album_name}"
    safe_subtitle = truncate_line_with_ellipsis(draw_context, subtitle_raw or "Spotify", font_artist, text_width)
    draw_context.text((text_left, text_cursor_y), safe_subtitle, font=font_artist, fill=65)
    text_cursor_y += 38 if is_landscape else 42

    meta_display = track_extra_meta or f"{page_tag or 'READY'}   |   300 PPI E-INK"
    safe_meta = truncate_line_with_ellipsis(draw_context, meta_display.upper(), font_meta, text_width)
    draw_context.text((text_left, text_cursor_y), safe_meta, font=font_meta, fill=105)

    # Scrubber aligned cleanly at bottom edge of card metadata block
    scrubber_y = cursor_y + card_height - (38 if is_landscape else 44)
    clamped_duration = max(duration_ms, 1)
    progress_ratio = min(1.0, max(0.0, progress_ms / clamped_duration))
    elapsed_str = format_milliseconds(progress_ms)
    remaining_str = f"-{format_milliseconds(max(0, clamped_duration - progress_ms))}"
    total_str = f"{remaining_str}  /  {format_milliseconds(clamped_duration)}"

    elapsed_box = draw_context.textbbox((0, 0), elapsed_str, font=font_meta)
    total_box = draw_context.textbbox((0, 0), total_str, font=font_meta)
    draw_context.text((text_left, scrubber_y - 6), elapsed_str, font=font_meta, fill=35)
    draw_context.text((card_right - 24 - (total_box[2] - total_box[0]), scrubber_y - 6), total_str, font=font_meta, fill=55)

    bar_left = text_left + (elapsed_box[2] - elapsed_box[0]) + 16
    bar_right = card_right - 24 - (total_box[2] - total_box[0]) - 16
    bar_span = max(80, bar_right - bar_left)
    bar_mid_y = scrubber_y + 4
    draw_context.rounded_rectangle([bar_left, bar_mid_y - 4, bar_right, bar_mid_y + 4], radius=4, fill=215)
    knob_x = bar_left + max(6, int(bar_span * progress_ratio))
    draw_context.rounded_rectangle([bar_left, bar_mid_y - 4, knob_x, bar_mid_y + 4], radius=4, fill=15)
    draw_context.ellipse([knob_x - 8, bar_mid_y - 8, knob_x + 8, bar_mid_y + 8], fill=12, outline=252, width=2)

    return cursor_y + card_height + (18 if is_landscape else 22)


def _measure_stanza_items(
    draw_context: ImageDraw.ImageDraw,
    block_lines: list[str],
    block_start: int,
    clamped_active: int,
    stage_text_width: int,
    is_landscape: bool,
) -> list[_MeasuredStanzaItem]:
    """Pre-measure wrapped dimensions of each line so the stanza centers vertically."""
    font_inactive = load_font(35 if is_landscape else 39, "serif")
    font_past = load_font(33 if is_landscape else 36, "serif_italic")
    font_active = load_font(44 if is_landscape else 48, "serif_bold")
    step_inactive = 44 if is_landscape else 48
    step_active = 54 if is_landscape else 58
    pill_pad_y = 16 if is_landscape else 20

    items: list[_MeasuredStanzaItem] = []
    for local_idx, raw_line in enumerate(block_lines):
        global_idx = block_start + local_idx
        is_active = global_idx == clamped_active
        is_past = global_idx < clamped_active
        chosen_font = font_active if is_active else (font_past if is_past else font_inactive)
        step_px = step_active if is_active else step_inactive
        wrapped = wrap_text_to_width(draw_context, raw_line, chosen_font, stage_text_width)[:2]
        if not wrapped:
            wrapped = ["..."]
        inner_h = len(wrapped) * step_px
        item_h = inner_h + (pill_pad_y * 2 if is_active else 6)
        items.append(
            _MeasuredStanzaItem(
                global_index=global_idx,
                is_active=is_active,
                is_past=is_past,
                wrapped_lines=wrapped,
                font_face=chosen_font,
                line_step_px=step_px,
                item_height_px=item_h,
            )
        )
    return items


def _draw_centered_stanza_stage(
    draw_context: ImageDraw.ImageDraw,
    lyric_lines: list[str],
    clamped_active: int,
    page_size: int,
    stage_top_y: int,
    stage_bottom_y: int,
    horizontal_margin: int,
    usable_width: int,
    is_landscape: bool,
    status_notice: str,
) -> None:
    """Draw the 5-to-6 line lyrics stanza horizontally AND vertically centered inside stage."""
    # Step 1: Frame the lyrics stage cleanly with subtle editorial border + corner accents.
    stage_right = horizontal_margin + usable_width
    draw_context.rounded_rectangle(
        [horizontal_margin, stage_top_y, stage_right, stage_bottom_y],
        radius=20,
        fill=254,
        outline=212,
        width=2,
    )
    center_x = horizontal_margin + (usable_width // 2)
    stage_height = max(120, stage_bottom_y - stage_top_y)

    if not lyric_lines:
        empty_font = load_font(42 if is_landscape else 46, "serif_italic")
        empty_lines = wrap_text_to_width(
            draw_context,
            status_notice or "Waiting for active Spotify playback or synced lyrics.",
            empty_font,
            usable_width - 120,
        )
        total_empty_h = len(empty_lines) * 56
        text_y = stage_top_y + max(20, (stage_height - total_empty_h) // 2)
        for part in empty_lines:
            part_box = draw_context.textbbox((0, 0), part, font=empty_font)
            part_x = center_x - ((part_box[2] - part_box[0]) // 2) - part_box[0]
            draw_context.text((part_x, text_y), part, font=empty_font, fill=80)
            text_y += 56
        return

    # Step 2: Measure all lines in the active page block and compute vertical center offset.
    block_start = (clamped_active // page_size) * page_size
    block_lines = lyric_lines[block_start : block_start + page_size]
    measured = _measure_stanza_items(
        draw_context=draw_context,
        block_lines=block_lines,
        block_start=block_start,
        clamped_active=clamped_active,
        stage_text_width=usable_width - 136,
        is_landscape=is_landscape,
    )

    line_gap = 20 if is_landscape else 26
    total_block_h = sum(item.item_height_px for item in measured) + max(0, len(measured) - 1) * line_gap
    if total_block_h > (stage_height - 70) and len(measured) > 1:
        excess = total_block_h - (stage_height - 70)
        line_gap = max(8, line_gap - ((excess // (len(measured) - 1)) + 1))
        total_block_h = sum(item.item_height_px for item in measured) + (len(measured) - 1) * line_gap

    cursor_y = stage_top_y + max(24, (stage_height - total_block_h) // 2)
    ornament_font = load_font(20, "mono")
    ornament_text = "*   *   *"
    orn_box = draw_context.textbbox((0, 0), ornament_text, font=ornament_font)
    orn_x = center_x - ((orn_box[2] - orn_box[0]) // 2)
    if cursor_y - 34 > stage_top_y + 8:
        draw_context.text((orn_x, cursor_y - 34), ornament_text, font=ornament_font, fill=175)

    # Step 3: Draw every stanza line centered horizontally with an inverted ink pill on active line.
    pill_pad_y = 16 if is_landscape else 20
    for item in measured:
        if cursor_y + item.item_height_px > stage_bottom_y - 12:
            break
        if item.is_active:
            max_line_w = max(
                draw_context.textbbox((0, 0), sub, font=item.font_face)[2]
                - draw_context.textbbox((0, 0), sub, font=item.font_face)[0]
                for sub in item.wrapped_lines
            )
            pill_w = min(usable_width - 48, max(int(usable_width * 0.62), max_line_w + 92))
            pill_left = center_x - (pill_w // 2)
            draw_context.rounded_rectangle(
                [pill_left, cursor_y, pill_left + pill_w, cursor_y + item.item_height_px],
                radius=18,
                fill=16,
            )
            text_y = cursor_y + pill_pad_y - 6
            text_fill = 253
        else:
            text_y = cursor_y
            text_fill = 140 if item.is_past else 42

        for sub_line in item.wrapped_lines:
            sub_box = draw_context.textbbox((0, 0), sub_line, font=item.font_face)
            sub_x = center_x - ((sub_box[2] - sub_box[0]) // 2) - sub_box[0]
            draw_context.text((sub_x, text_y), sub_line, font=item.font_face, fill=text_fill)
            text_y += item.line_step_px

        cursor_y += item.item_height_px + line_gap

    if cursor_y + 18 < stage_bottom_y - 8:
        draw_context.text((orn_x, cursor_y - line_gap + 16), ornament_text, font=ornament_font, fill=175)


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
    cover_image_bytes: bytes | None = None,
    track_extra_meta: str = "",
) -> RenderedFrame:
    """Render editorial centered 5-to-6 line Spotify lyrics with dithered cover art & details."""
    # Step 1: Resolve upright geometry and format live clock and header details.
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    is_landscape = orientation != "portrait"
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 44 if is_landscape else 48
    usable_width = canvas_width - (horizontal_margin * 2)

    clock_label = current_time_text or format_current_clock(clock_24h=clock_24h)
    date_tag = datetime.now().strftime("%a %b %d").upper()
    playback_badge = "PLAYING" if is_playing else "PAUSED"
    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text=f"SPOTIFY {playback_badge} | {lyrics_source.upper()}",
        right_status_text=f"{date_tag}   {clock_label}",
        compact_vertical=is_landscape,
    )

    # Step 2: Compute pagination metadata cleanly before painting the hero track card.
    page_size = 5 if is_landscape else 6
    total_lines = len(lyric_lines)
    clamped_active = min(max(0, active_line_index), max(0, total_lines - 1))
    page_index = clamped_active // page_size if total_lines else 0
    total_pages = max(1, (total_lines + page_size - 1) // page_size) if total_lines else 1
    pct_done = min(100, int(round((progress_ms / max(duration_ms, 1)) * 100)))
    page_tag = f"STANZA {page_index + 1}/{total_pages}  |  CUE {clamped_active + 1}/{max(1, total_lines)}"

    cursor_y = _draw_track_hero_card(
        canvas=canvas,
        draw_context=draw_context,
        cursor_y=cursor_y,
        horizontal_margin=horizontal_margin,
        usable_width=usable_width,
        is_landscape=is_landscape,
        track_title=track_title,
        artist_name=artist_name,
        album_name=album_name,
        track_extra_meta=track_extra_meta or f"{page_tag}  |  {pct_done}% COMPLETE",
        progress_ms=progress_ms,
        duration_ms=duration_ms,
        page_tag=page_tag,
        cover_image_bytes=cover_image_bytes,
    )

    # Step 3: Draw vertically + horizontally centered lyrics stage inside middle viewport.
    footer_top_y = canvas_height - (72 if is_landscape else 82)
    _draw_centered_stanza_stage(
        draw_context=draw_context,
        lyric_lines=lyric_lines,
        clamped_active=clamped_active,
        page_size=page_size,
        stage_top_y=cursor_y,
        stage_bottom_y=footer_top_y - 16,
        horizontal_margin=horizontal_margin,
        usable_width=usable_width,
        is_landscape=is_landscape,
        status_notice=status_notice,
    )

    # Step 4: Draw balanced 3-part telemetry footer with next-line preview and cue counter.
    draw_context.line([(horizontal_margin, footer_top_y), (canvas_width - horizontal_margin, footer_top_y)], fill=185, width=2)
    footer_font = load_font(20 if is_landscape else 22, "mono")
    footer_italic = load_font(22 if is_landscape else 24, "serif_italic")

    next_line_text = ""
    if total_lines > 0 and clamped_active + 1 < total_lines:
        next_line_text = f"Next: {lyric_lines[clamped_active + 1]}"
    elif status_notice:
        next_line_text = status_notice
    else:
        next_line_text = "Tap Kindle screen anytime to exit"

    left_footer = f"STANZA {page_index + 1}/{total_pages}"
    right_footer = f"CUE {clamped_active + 1}/{max(1, total_lines)}  •  {pct_done}%"
    draw_context.text((horizontal_margin, footer_top_y + 18), left_footer, font=footer_font, fill=80)

    right_box = draw_context.textbbox((0, 0), right_footer, font=footer_font)
    right_w = right_box[2] - right_box[0]
    draw_context.text((canvas_width - horizontal_margin - right_w, footer_top_y + 18), right_footer, font=footer_font, fill=80)

    left_box = draw_context.textbbox((0, 0), left_footer, font=footer_font)
    mid_max_w = max(140, usable_width - (left_box[2] - left_box[0]) - right_w - 84)
    safe_mid = truncate_line_with_ellipsis(draw_context, next_line_text, footer_italic, mid_max_w)
    mid_box = draw_context.textbbox((0, 0), safe_mid, font=footer_italic)
    mid_x = ((canvas_width - (mid_box[2] - mid_box[0])) // 2) - mid_box[0]
    draw_context.text((mid_x, footer_top_y + 15), safe_mid, font=footer_italic, fill=45)

    # Step 5: Quantize progress to 5-second buckets inside delta hash so active cue flips control updates.
    active_offset_in_page = clamped_active % page_size if total_lines else 0
    page_flipped = total_lines > 0 and active_offset_in_page == 0
    delta_signature = (
        f"spotify|{orientation}|{clock_label}|{track_title}|{artist_name}|{is_playing}|{clamped_active}|{status_notice}"
    ).encode("utf-8")
    return build_frame_pair(
        upright_canvas=canvas,
        orientation=orientation,
        delta_signature=delta_signature,
        recommended_poll_ms=800 if is_playing else 4000,
        full_refresh_recommended=page_flipped,
    )


def render_table_clock_frame(
    now_playing_summary: str = "",
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
    orientation: OrientationMode = "portrait",
    now_dt: datetime | None = None,
    clock_24h: bool = False,
) -> RenderedFrame:
    """Render an oversized high-contrast editorial desk table clock in portrait or landscape."""
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    is_landscape = orientation != "portrait"
    current_dt = now_dt or datetime.now()
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 48
    usable_width = canvas_width - (horizontal_margin * 2)

    if clock_24h:
        time_main = current_dt.strftime("%H:%M")
        meridiem_label = "24H STANDALONE"
    else:
        time_main = current_dt.strftime("%I:%M").lstrip("0")
        meridiem_label = f"{current_dt.strftime('%p')}   STAND-BY"

    date_headline = current_dt.strftime("%A, %B %d, %Y")
    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text="TABLE CLOCK | PW3 DESK",
        right_status_text=meridiem_label,
        compact_vertical=is_landscape,
    )

    clock_font_size = 360 if is_landscape else 300
    font_clock = load_font(clock_font_size, "clock")
    font_date = load_font(52 if is_landscape else 48, "serif_italic")
    font_footer = load_font(26 if is_landscape else 28, "mono")

    clock_box = draw_context.textbbox((0, 0), time_main, font=font_clock)
    clock_width = clock_box[2] - clock_box[0]
    clock_height = clock_box[3] - clock_box[1]
    clock_x = ((canvas_width - clock_width) // 2) - clock_box[0]
    available_mid_height = (canvas_height - 130) - cursor_y
    clock_y = cursor_y + max(20, (available_mid_height - clock_height - 110) // 2) - clock_box[1]
    draw_context.text((clock_x, clock_y), time_main, font=font_clock, fill=10)

    date_y = clock_y + clock_box[1] + clock_height + 46
    date_box = draw_context.textbbox((0, 0), date_headline, font=font_date)
    date_x = (canvas_width - (date_box[2] - date_box[0])) // 2
    draw_context.text((date_x, date_y), date_headline, font=font_date, fill=70)

    footer_y = canvas_height - 74
    draw_context.line([(horizontal_margin, footer_y - 20), (canvas_width - horizontal_margin, footer_y - 20)], fill=195, width=2)
    footer_text = now_playing_summary or "Kindle Paperwhite 3   |   Tap screen anytime to exit"
    safe_footer = truncate_line_with_ellipsis(draw_context, footer_text, font_footer, usable_width)
    footer_box = draw_context.textbbox((0, 0), safe_footer, font=font_footer)
    footer_x = (canvas_width - (footer_box[2] - footer_box[0])) // 2
    draw_context.text((footer_x, footer_y), safe_footer, font=font_footer, fill=90)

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
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    is_landscape = orientation != "portrait"
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 48
    usable_width = canvas_width - (horizontal_margin * 2)

    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text=f"LEADERBOARD | {source_label.upper()}",
        right_status_text=updated_label,
        compact_vertical=is_landscape,
    )

    font_title = load_font(50 if is_landscape else 56, "serif_bold")
    font_sub = load_font(30 if is_landscape else 34, "serif_italic")
    safe_title = truncate_line_with_ellipsis(draw_context, title or "Leaderboard", font_title, usable_width)
    draw_context.text((horizontal_margin, cursor_y), safe_title, font=font_title, fill=0)
    cursor_y += 60 if is_landscape else 68

    safe_sub = truncate_line_with_ellipsis(draw_context, subtitle or "", font_sub, usable_width)
    if safe_sub:
        draw_context.text((horizontal_margin, cursor_y), safe_sub, font=font_sub, fill=80)
        cursor_y += 42 if is_landscape else 50

    draw_context.line([(horizontal_margin, cursor_y), (canvas_width - horizontal_margin, cursor_y)], fill=190, width=2)
    cursor_y += 18 if is_landscape else 24

    normalized_entries = list(entries)[:9]
    if not normalized_entries:
        empty_font = load_font(38, "serif")
        draw_context.text((horizontal_margin, cursor_y + 40), "No leaderboard entries configured yet.", font=empty_font, fill=90)
    else:
        _draw_leaderboard_rows(
            draw_context=draw_context,
            entries=normalized_entries,
            start_y=cursor_y,
            horizontal_margin=horizontal_margin,
            usable_width=usable_width,
            max_y=canvas_height - 36,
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
    font_rank = load_font(32 if is_landscape else 36, "serif_bold")
    font_name = load_font(36 if is_landscape else 38, "bold")
    font_detail = load_font(24 if is_landscape else 26, "regular")
    font_score = load_font(30 if is_landscape else 34, "mono")
    font_delta = load_font(22 if is_landscape else 24, "mono")
    row_height = 100 if is_landscape else 110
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
            [horizontal_margin + 18, cursor_y + 16, horizontal_margin + 88, cursor_y + row_height - 16],
            radius=10,
            fill=badge_fill,
        )
        rank_label = f"#{row_rank}"
        rank_box = draw_context.textbbox((0, 0), rank_label, font=font_rank)
        rank_x = horizontal_margin + 18 + ((70 - (rank_box[2] - rank_box[0])) // 2)
        draw_context.text((rank_x, cursor_y + ((row_height - (rank_box[3] - rank_box[1])) // 2) - rank_box[1]), rank_label, font=font_rank, fill=badge_text_color)

        score_box = draw_context.textbbox((0, 0), row_score, font=font_score)
        score_width = score_box[2] - score_box[0]
        score_x = horizontal_margin + usable_width - 24 - score_width
        draw_context.text((score_x, cursor_y + 14), row_score, font=font_score, fill=text_primary)

        if row_delta:
            delta_box = draw_context.textbbox((0, 0), row_delta, font=font_delta)
            delta_x = horizontal_margin + usable_width - 24 - (delta_box[2] - delta_box[0])
            draw_context.text((delta_x, cursor_y + row_height - 40), row_delta, font=font_delta, fill=text_secondary)

        name_max_width = max(180, (score_x - 24) - (horizontal_margin + 108))
        safe_name = truncate_line_with_ellipsis(draw_context, row_name, font_name, name_max_width)
        draw_context.text((horizontal_margin + 108, cursor_y + 14), safe_name, font=font_name, fill=text_primary)

        if row_subtitle:
            safe_detail = truncate_line_with_ellipsis(draw_context, row_subtitle, font_detail, name_max_width)
            draw_context.text((horizontal_margin + 108, cursor_y + row_height - 40), safe_detail, font=font_detail, fill=text_secondary)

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
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    with Image.open(image_path) as source_image:
        normalized_image = ImageOps.exif_transpose(source_image)
        if normalized_image.mode in ("RGBA", "LA") or ("transparency" in normalized_image.info):
            rgba_image = normalized_image.convert("RGBA")
            white_backdrop = Image.new("RGBA", rgba_image.size, (255, 255, 255, 255))
            composited_image = Image.alpha_composite(white_backdrop, rgba_image).convert("L")
        else:
            composited_image = normalized_image.convert("L")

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

    fitted_canvas = ImageEnhance.Contrast(fitted_canvas).enhance(1.08)
    if dither_enabled:
        fitted_canvas = _quantize_16_shade_dither(fitted_canvas)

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
    horizontal_margin = 52
    usable_width = canvas_width - (horizontal_margin * 2)

    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text=f"KINDLE DESK HUB | {mode_name.upper()}",
        right_status_text=format_current_clock(),
        compact_vertical=(orientation != "portrait"),
    )

    font_title = load_font(54 if orientation != "portrait" else 62, "serif_bold")
    font_body = load_font(36 if orientation != "portrait" else 40, "serif")
    font_mono = load_font(28 if orientation != "portrait" else 30, "mono")

    for line_part in wrap_text_to_width(draw_context, headline, font_title, usable_width):
        draw_context.text((horizontal_margin, cursor_y + 24), line_part, font=font_title, fill=10)
        cursor_y += 66

    cursor_y += 32
    for body_part in wrap_text_to_width(draw_context, instruction_text, font_body, usable_width):
        draw_context.text((horizontal_margin, cursor_y), body_part, font=font_body, fill=75)
        cursor_y += 50

    cursor_y += 34
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, horizontal_margin + usable_width, cursor_y + 92],
        radius=14,
        fill=244,
        outline=180,
        width=2,
    )
    safe_url = truncate_line_with_ellipsis(draw_context, server_url, font_mono, usable_width - 40)
    draw_context.text((horizontal_margin + 20, cursor_y + 28), safe_url, font=font_mono, fill=15)

    return build_frame_pair(
        upright_canvas=canvas,
        orientation=orientation,
        delta_signature=None,
        recommended_poll_ms=5000,
        full_refresh_recommended=True,
    )
