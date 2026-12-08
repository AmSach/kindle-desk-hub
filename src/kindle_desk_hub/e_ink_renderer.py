"""E-Ink canvas renderer tuned for Kindle Paperwhite 3 (1072x1448, 300 PPI).

Renders high-contrast editorial typography (Georgia Serif, Dubai Sans, Cascadia Mono)
sized generously for comfortable across-the-desk legibility on a 6-inch PW3 screen,
complete with dithered album art sleeves and centered paged lyric stanzas.
"""

from __future__ import annotations

import hashlib
import io
import json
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
    spindle_r = 6
    draw_context.ellipse([center_x - spindle_r, center_y - spindle_r, center_x + spindle_r, center_y + spindle_r], fill=15)


def draw_header_bar(
    draw_context: ImageDraw.ImageDraw,
    canvas_width: int,
    badge_text: str,
    right_status_text: str,
    compact_vertical: bool = False,
) -> int:
    """Draw a bold oversized obsidian masthead band across the top and return next y-offset."""
    # Step 1: Anchor top edge with a generous dark ink header for 6-inch desk distance readability.
    horizontal_margin = 30 if compact_vertical else 32
    top_margin = 22 if compact_vertical else 28
    bar_height = 78 if compact_vertical else 88
    bar_right = canvas_width - horizontal_margin

    draw_context.rounded_rectangle(
        [horizontal_margin, top_margin, bar_right, top_margin + bar_height],
        radius=16,
        fill=18,
    )

    # Step 2: Place high-contrast inverted pill and larger descriptor cleanly inside masthead.
    font_pill = load_font(26 if compact_vertical else 28, "mono")
    font_meta = load_font(38 if compact_vertical else 42, "serif_bold")
    left_parts = [part.strip() for part in badge_text.split("|", 1)]
    pill_label = left_parts[0]
    pill_box = draw_context.textbbox((0, 0), pill_label, font=font_pill)
    pill_text_h = pill_box[3] - pill_box[1]
    pill_w = (pill_box[2] - pill_box[0]) + 34
    pill_h = pill_text_h + 20
    pill_x = horizontal_margin + 16
    pill_y = top_margin + ((bar_height - pill_h) // 2)
    draw_context.rounded_rectangle([pill_x, pill_y, pill_x + pill_w, pill_y + pill_h], radius=10, fill=250)
    draw_context.text((pill_x + 17, pill_y + 10 - pill_box[1]), pill_label, font=font_pill, fill=15)

    if len(left_parts) > 1 and left_parts[1]:
        sub_label = left_parts[1]
        sub_box = draw_context.textbbox((0, 0), sub_label, font=font_pill)
        sub_y = top_margin + ((bar_height - (sub_box[3] - sub_box[1])) // 2) - sub_box[1]
        draw_context.text((pill_x + pill_w + 18, sub_y), sub_label, font=font_pill, fill=225)

    # Step 3: Right-align clock and date prominently inside masthead band.
    status_box = draw_context.textbbox((0, 0), right_status_text, font=font_meta)
    status_w = status_box[2] - status_box[0]
    status_h = status_box[3] - status_box[1]
    status_y = top_margin + ((bar_height - status_h) // 2) - status_box[1]
    draw_context.text((bar_right - 22 - status_w, status_y), right_status_text, font=font_meta, fill=253)

    return top_margin + bar_height + (16 if compact_vertical else 18)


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
    """Draw generously proportioned track card with album art, metadata, and scrubber."""
    card_height = 208 if is_landscape else 232
    card_right = horizontal_margin + usable_width
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, card_right, cursor_y + card_height],
        radius=18,
        fill=247,
        outline=185,
        width=2,
    )

    tile_size = 162 if is_landscape else 182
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

    text_left = tile_x + tile_size + 26
    text_width = max(240, (card_right - 22) - text_left)
    text_cursor_y = cursor_y + (16 if is_landscape else 20)

    long_title = len(track_title) > 22
    title_size = (46 if long_title else 52) if is_landscape else (44 if long_title else 52)
    font_title = load_font(title_size, "serif_bold")
    font_artist = load_font(33 if is_landscape else 35, "serif_italic")
    font_meta = load_font(25 if is_landscape else 26, "mono")

    safe_title = truncate_line_with_ellipsis(draw_context, track_title or "No Track Active", font_title, text_width)
    draw_context.text((text_left, text_cursor_y), safe_title, font=font_title, fill=10)
    text_cursor_y += 56 if is_landscape else 60

    subtitle_raw = artist_name if not album_name else f"{artist_name}  |  {album_name}"
    safe_subtitle = truncate_line_with_ellipsis(draw_context, subtitle_raw or "Spotify", font_artist, text_width)
    draw_context.text((text_left, text_cursor_y), safe_subtitle, font=font_artist, fill=55)
    text_cursor_y += 44 if is_landscape else 48

    meta_display = track_extra_meta or f"{page_tag or 'READY'}  |  300 PPI E-INK"
    safe_meta = truncate_line_with_ellipsis(draw_context, meta_display.upper(), font_meta, text_width)
    draw_context.text((text_left, text_cursor_y), safe_meta, font=font_meta, fill=90)

    # Prominent scrubber row at bottom of card
    scrubber_y = cursor_y + card_height - (42 if is_landscape else 46)
    clamped_duration = max(duration_ms, 1)
    progress_ratio = min(1.0, max(0.0, progress_ms / clamped_duration))
    elapsed_str = format_milliseconds(progress_ms)
    remaining_str = f"-{format_milliseconds(max(0, clamped_duration - progress_ms))}"
    total_str = f"{remaining_str} / {format_milliseconds(clamped_duration)}"

    elapsed_box = draw_context.textbbox((0, 0), elapsed_str, font=font_meta)
    total_box = draw_context.textbbox((0, 0), total_str, font=font_meta)
    draw_context.text((text_left, scrubber_y - 8), elapsed_str, font=font_meta, fill=25)
    draw_context.text((card_right - 22 - (total_box[2] - total_box[0]), scrubber_y - 8), total_str, font=font_meta, fill=45)

    bar_left = text_left + (elapsed_box[2] - elapsed_box[0]) + 14
    bar_right = card_right - 22 - (total_box[2] - total_box[0]) - 14
    bar_span = max(80, bar_right - bar_left)
    bar_mid_y = scrubber_y + 4
    draw_context.rounded_rectangle([bar_left, bar_mid_y - 5, bar_right, bar_mid_y + 5], radius=5, fill=215)
    knob_x = bar_left + max(7, int(bar_span * progress_ratio))
    draw_context.rounded_rectangle([bar_left, bar_mid_y - 5, knob_x, bar_mid_y + 5], radius=5, fill=15)
    draw_context.ellipse([knob_x - 10, bar_mid_y - 10, knob_x + 10, bar_mid_y + 10], fill=12, outline=252, width=2)

    return cursor_y + card_height + (16 if is_landscape else 18)


def _measure_stanza_items(
    draw_context: ImageDraw.ImageDraw,
    block_lines: list[str],
    block_start: int,
    clamped_active: int,
    stage_text_width: int,
    is_landscape: bool,
) -> list[_MeasuredStanzaItem]:
    """Pre-measure edge-to-edge scaled lyric items with tight natural line rhythm."""
    font_inactive = load_font(50 if is_landscape else 56, "serif")
    font_past = load_font(44 if is_landscape else 50, "serif_italic")
    font_active = load_font(58 if is_landscape else 64, "serif_bold")
    step_inactive = 52 if is_landscape else 58
    step_active = 62 if is_landscape else 68
    pill_pad_y = 14 if is_landscape else 16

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
        item_h = inner_h + (pill_pad_y * 2 if is_active else 4)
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
    # Step 1: Frame lyrics stage edge-to-edge with crisp border matching 6-inch glass.
    stage_right = horizontal_margin + usable_width
    draw_context.rounded_rectangle(
        [horizontal_margin, stage_top_y, stage_right, stage_bottom_y],
        radius=20,
        fill=254,
        outline=205,
        width=2,
    )
    center_x = horizontal_margin + (usable_width // 2)
    stage_height = max(120, stage_bottom_y - stage_top_y)

    if not lyric_lines:
        empty_font = load_font(48 if is_landscape else 52, "serif_italic")
        empty_lines = wrap_text_to_width(
            draw_context,
            status_notice or "Waiting for active Spotify playback or synced lyrics.",
            empty_font,
            usable_width - 88,
        )
        total_empty_h = len(empty_lines) * 64
        text_y = stage_top_y + max(20, (stage_height - total_empty_h) // 2)
        for part in empty_lines:
            part_box = draw_context.textbbox((0, 0), part, font=empty_font)
            part_x = center_x - ((part_box[2] - part_box[0]) // 2) - part_box[0]
            draw_context.text((part_x, text_y), part, font=empty_font, fill=75)
            text_y += 64
        return

    # Step 2: Measure all lines in active block and keep compact edge-to-edge spacing.
    block_start = (clamped_active // page_size) * page_size
    block_lines = lyric_lines[block_start : block_start + page_size]
    measured = _measure_stanza_items(
        draw_context=draw_context,
        block_lines=block_lines,
        block_start=block_start,
        clamped_active=clamped_active,
        stage_text_width=usable_width - 28,
        is_landscape=is_landscape,
    )

    line_gap = 6 if is_landscape else 8
    total_block_h = sum(item.item_height_px for item in measured) + max(0, len(measured) - 1) * line_gap
    if total_block_h > (stage_height - 32) and len(measured) > 1:
        excess = total_block_h - (stage_height - 32)
        line_gap = max(2, line_gap - ((excess // (len(measured) - 1)) + 1))
        total_block_h = sum(item.item_height_px for item in measured) + (len(measured) - 1) * line_gap

    cursor_y = stage_top_y + max(10, (stage_height - total_block_h) // 2)
    ornament_font = load_font(22, "mono")
    ornament_text = "*   *   *"
    orn_box = draw_context.textbbox((0, 0), ornament_text, font=ornament_font)
    orn_x = center_x - ((orn_box[2] - orn_box[0]) // 2)
    if cursor_y - 28 > stage_top_y + 8:
        draw_context.text((orn_x, cursor_y - 28), ornament_text, font=ornament_font, fill=175)

    # Step 3: Draw active lyric with a soft highlight pill fitted tightly to the text width only.
    pill_pad_y = 14 if is_landscape else 16
    for item in measured:
        if cursor_y + item.item_height_px > stage_bottom_y - 8:
            break
        if item.is_active:
            max_line_w = max(
                draw_context.textbbox((0, 0), sub, font=item.font_face)[2]
                - draw_context.textbbox((0, 0), sub, font=item.font_face)[0]
                for sub in item.wrapped_lines
            )
            pill_w = min(usable_width - 16, max_line_w + 48)
            pill_left = center_x - (pill_w // 2)
            draw_context.rounded_rectangle(
                [pill_left, cursor_y, pill_left + pill_w, cursor_y + item.item_height_px],
                radius=14,
                fill=230,
                outline=155,
                width=2,
            )
            text_y = cursor_y + pill_pad_y - 4
            text_fill = 5
        else:
            text_y = cursor_y
            text_fill = 135 if item.is_past else 38

        for sub_line in item.wrapped_lines:
            sub_box = draw_context.textbbox((0, 0), sub_line, font=item.font_face)
            sub_x = center_x - ((sub_box[2] - sub_box[0]) // 2) - sub_box[0]
            draw_context.text((sub_x, text_y), sub_line, font=item.font_face, fill=text_fill)
            text_y += item.line_step_px

        cursor_y += item.item_height_px + line_gap

    if cursor_y + 18 < stage_bottom_y - 8:
        draw_context.text((orn_x, cursor_y - line_gap + 14), ornament_text, font=ornament_font, fill=170)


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
    """Render editorial centered 5-to-6 line Spotify lyrics sized cleanly for a 6-inch PW3."""
    # Step 1: Resolve upright geometry and draw oversized obsidian masthead.
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    is_landscape = orientation != "portrait"
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 30 if is_landscape else 32
    usable_width = canvas_width - (horizontal_margin * 2)

    clock_label = current_time_text or format_current_clock(clock_24h=clock_24h)
    date_tag = datetime.now().strftime("%a %b %d").upper()
    playback_badge = "PLAYING" if is_playing else "PAUSED"
    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text=f"SPOTIFY {playback_badge} | {lyrics_source.upper()}",
        right_status_text=f"{date_tag}  {clock_label}",
        compact_vertical=is_landscape,
    )

    # Step 2: Paint generous hero track card with dithered album art & track details.
    page_size = 5 if is_landscape else 6
    total_lines = len(lyric_lines)
    clamped_active = min(max(0, active_line_index), max(0, total_lines - 1))
    page_index = clamped_active // page_size if total_lines else 0
    total_pages = max(1, (total_lines + page_size - 1) // page_size) if total_lines else 1
    pct_done = min(100, int(round((progress_ms / max(duration_ms, 1)) * 100)))
    page_tag = f"STANZA {page_index + 1}/{total_pages} | CUE {clamped_active + 1}/{max(1, total_lines)}"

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
        track_extra_meta=track_extra_meta or f"{page_tag}  |  {pct_done}% DONE",
        progress_ms=progress_ms,
        duration_ms=duration_ms,
        page_tag=page_tag,
        cover_image_bytes=cover_image_bytes,
    )

    # Step 3: Render vertically + horizontally centered lyrics stage across middle viewport.
    footer_top_y = canvas_height - (78 if is_landscape else 88)
    _draw_centered_stanza_stage(
        draw_context=draw_context,
        lyric_lines=lyric_lines,
        clamped_active=clamped_active,
        page_size=page_size,
        stage_top_y=cursor_y,
        stage_bottom_y=footer_top_y - 14,
        horizontal_margin=horizontal_margin,
        usable_width=usable_width,
        is_landscape=is_landscape,
        status_notice=status_notice,
    )

    # Step 4: Render larger 3-part footer telemetry readable from desk distance.
    draw_context.line([(horizontal_margin, footer_top_y), (canvas_width - horizontal_margin, footer_top_y)], fill=180, width=2)
    footer_font = load_font(25 if is_landscape else 26, "mono")
    footer_italic = load_font(27 if is_landscape else 29, "serif_italic")

    if total_lines > 0 and clamped_active + 1 < total_lines:
        next_line_text = f"Next: {lyric_lines[clamped_active + 1]}"
    elif status_notice:
        next_line_text = status_notice
    else:
        next_line_text = "Tap Kindle screen anytime to exit"

    left_footer = f"STANZA {page_index + 1}/{total_pages}"
    right_footer = f"CUE {clamped_active + 1}/{max(1, total_lines)} • {pct_done}%"
    draw_context.text((horizontal_margin, footer_top_y + 18), left_footer, font=footer_font, fill=65)

    right_box = draw_context.textbbox((0, 0), right_footer, font=footer_font)
    right_w = right_box[2] - right_box[0]
    draw_context.text((canvas_width - horizontal_margin - right_w, footer_top_y + 18), right_footer, font=footer_font, fill=65)

    left_box = draw_context.textbbox((0, 0), left_footer, font=footer_font)
    mid_max_w = max(140, usable_width - (left_box[2] - left_box[0]) - right_w - 64)
    safe_mid = truncate_line_with_ellipsis(draw_context, next_line_text, footer_italic, mid_max_w)
    mid_box = draw_context.textbbox((0, 0), safe_mid, font=footer_italic)
    mid_x = ((canvas_width - (mid_box[2] - mid_box[0])) // 2) - mid_box[0]
    draw_context.text((mid_x, footer_top_y + 15), safe_mid, font=footer_italic, fill=35)

    # Step 5: Compute delta hash from cue state and wall clock so sub-cue ticks never flash screen.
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


FALLBACK_CLOCK_QUOTES: tuple[tuple[str, str], ...] = (
    ("Waste no more time arguing what a good man should be. Be one.", "Marcus Aurelius"),
    ("We suffer more often in imagination than in reality.", "Seneca"),
    ("Nothing outside yourself can make you stronger. Build from within.", "Miyamoto Musashi"),
    ("How long are you going to wait before you demand the best for yourself?", "Epictetus"),
    ("He who has a why to live can bear almost any how.", "Friedrich Nietzsche"),
    ("The obstacle in the path becomes the path. Within it lies clarity.", "Marcus Aurelius"),
    ("Make something people genuinely want.", "Paul Graham"),
    ("Play iterated games. All big returns in life come from compound interest.", "Naval Ravikant"),
    ("Spend each day trying to be a little wiser than when you woke up.", "Charlie Munger"),
    ("Real artists ship.", "Steve Jobs"),
    ("Character is destiny.", "Heraclitus"),
    ("Begin at once to live, and count each separate day as a separate life.", "Seneca"),
    ("Knowing is not enough, we must apply. Willing is not enough, we must do.", "Johann Wolfgang von Goethe"),
    ("The best way to predict the future is to invent it.", "Alan Kay"),
)


def _load_curated_quotes_bank() -> tuple[tuple[str, str], ...]:
    """Load the bundled multi-thousand curated quote library once with safe fallback."""
    bank_path = Path(__file__).resolve().parent / "quotes_bank.json"
    if not bank_path.is_file():
        return FALLBACK_CLOCK_QUOTES
    try:
        raw_items = json.loads(bank_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return FALLBACK_CLOCK_QUOTES
    loaded: list[tuple[str, str]] = []
    for item in raw_items:
        if isinstance(item, dict) and item.get("text"):
            loaded.append((str(item["text"]).strip(), str(item.get("author") or "Unknown").strip()))
    return tuple(loaded) if loaded else FALLBACK_CLOCK_QUOTES


CLOCK_QUOTES: tuple[tuple[str, str], ...] = _load_curated_quotes_bank()


def select_clock_quote(current_dt: datetime, interval_minutes: int = 1) -> tuple[str, str]:
    """Deterministically pick a curated quote changing every minute across 2,800+ entries."""
    step_minutes = max(1, interval_minutes)
    total_minutes = (current_dt.toordinal() * 1440) + (current_dt.hour * 60) + current_dt.minute
    slot_index = (total_minutes // step_minutes) % len(CLOCK_QUOTES)
    return CLOCK_QUOTES[slot_index]


def render_table_clock_frame(
    now_playing_summary: str = "",
    screen_width: int = DEFAULT_WIDTH,
    screen_height: int = DEFAULT_HEIGHT,
    orientation: OrientationMode = "portrait",
    now_dt: datetime | None = None,
    clock_24h: bool = False,
    quote_text: str | None = None,
    quote_author: str | None = None,
) -> RenderedFrame:
    """Render a bold oversized editorial desk table clock with rotating quotes."""
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    is_landscape = orientation != "portrait"
    current_dt = now_dt or datetime.now()
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 36
    usable_width = canvas_width - (horizontal_margin * 2)

    if clock_24h:
        time_main = current_dt.strftime("%H:%M")
        meridiem_label = "24H DESK"
    else:
        time_main = current_dt.strftime("%I:%M").lstrip("0")
        meridiem_label = f"{current_dt.strftime('%p')}  STAND-BY"

    default_quote, default_author = select_clock_quote(current_dt)
    chosen_quote = (quote_text if quote_text is not None else default_quote).strip()
    chosen_author = (quote_author if quote_author is not None else default_author).strip()
    date_headline = current_dt.strftime("%A, %B %d, %Y")

    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text="TABLE CLOCK | PW3 DESK",
        right_status_text=meridiem_label,
        compact_vertical=is_landscape,
    )

    clock_font_size = 330 if is_landscape else 300
    font_clock = load_font(clock_font_size, "clock")
    font_date = load_font(52 if is_landscape else 46, "serif_italic")
    font_quote = load_font(36 if is_landscape else 38, "serif_italic")
    font_author = load_font(26 if is_landscape else 28, "mono")
    font_footer = load_font(30 if is_landscape else 32, "mono")

    clock_box = draw_context.textbbox((0, 0), time_main, font=font_clock)
    clock_width = clock_box[2] - clock_box[0]
    clock_height = clock_box[3] - clock_box[1]
    clock_x = ((canvas_width - clock_width) // 2) - clock_box[0]

    date_box = draw_context.textbbox((0, 0), date_headline, font=font_date)
    date_height = date_box[3] - date_box[1]
    wrapped_quote = wrap_text_to_width(draw_context, f'"{chosen_quote}"', font_quote, usable_width - 80)[:3]
    quote_block_height = (len(wrapped_quote) * 48) + 64

    footer_y = canvas_height - 76
    total_center_height = clock_height + 36 + date_height + 38 + quote_block_height
    available_mid_height = (footer_y - 26) - cursor_y
    top_anchor_y = cursor_y + max(14, (available_mid_height - total_center_height) // 2)

    clock_y = top_anchor_y - clock_box[1]
    draw_context.text((clock_x, clock_y), time_main, font=font_clock, fill=10)

    date_y = top_anchor_y + clock_height + 36 - date_box[1]
    date_x = (canvas_width - (date_box[2] - date_box[0])) // 2
    draw_context.text((date_x, date_y), date_headline, font=font_date, fill=55)

    divider_y = top_anchor_y + clock_height + 36 + date_height + 28
    half_rule = 110
    draw_context.line(
        [(canvas_width // 2 - half_rule, divider_y), (canvas_width // 2 + half_rule, divider_y)],
        fill=165,
        width=2,
    )

    quote_y = divider_y + 24
    for quote_line in wrapped_quote:
        q_box = draw_context.textbbox((0, 0), quote_line, font=font_quote)
        q_x = (canvas_width - (q_box[2] - q_box[0])) // 2
        draw_context.text((q_x, quote_y), quote_line, font=font_quote, fill=20)
        quote_y += 48

    if chosen_author:
        author_label = f"-- {chosen_author.upper()} --"
        a_box = draw_context.textbbox((0, 0), author_label, font=font_author)
        a_x = (canvas_width - (a_box[2] - a_box[0])) // 2
        draw_context.text((a_x, quote_y + 8), author_label, font=font_author, fill=85)

    draw_context.line([(horizontal_margin, footer_y - 18), (canvas_width - horizontal_margin, footer_y - 18)], fill=190, width=2)
    footer_text = now_playing_summary or f"Kindle Paperwhite 3  |  1m Quote Bank ({len(CLOCK_QUOTES):,})"
    safe_footer = truncate_line_with_ellipsis(draw_context, footer_text, font_footer, usable_width)
    footer_box = draw_context.textbbox((0, 0), safe_footer, font=font_footer)
    footer_x = (canvas_width - (footer_box[2] - footer_box[0])) // 2
    draw_context.text((footer_x, footer_y), safe_footer, font=font_footer, fill=80)

    delta_signature = (
        f"clock|{orientation}|{clock_24h}|{time_main}|{meridiem_label}|{date_headline}|{chosen_quote}|{chosen_author}|{now_playing_summary}"
    ).encode("utf-8")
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
    scroll_offset: int = 0,
) -> RenderedFrame:
    """Render a refined editorial 300 PPI e-ink checklist or leaderboard without heavy clutter."""
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    is_landscape = orientation != "portrait"
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 36
    usable_width = canvas_width - (horizontal_margin * 2)

    all_entries = list(entries)
    total_count = len(all_entries)
    row_height = 80 if is_landscape else 86
    row_gap = 2

    header_prefix = "STARTUP TO-DO" if "TODO" in source_label.upper() else "LEADERBOARD"
    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text=f"{header_prefix} | {source_label.upper()}",
        right_status_text=updated_label,
        compact_vertical=is_landscape,
    )

    font_title = load_font(42 if is_landscape else 46, "serif_bold")
    font_sub = load_font(24 if is_landscape else 26, "serif_italic")
    safe_title = truncate_line_with_ellipsis(draw_context, title or "BAIS Startup To-Do", font_title, usable_width)
    draw_context.text((horizontal_margin, cursor_y), safe_title, font=font_title, fill=10)
    cursor_y += 50 if is_landscape else 56

    safe_sub = truncate_line_with_ellipsis(draw_context, subtitle or "", font_sub, usable_width)
    if safe_sub:
        draw_context.text((horizontal_margin, cursor_y), safe_sub, font=font_sub, fill=90)
        cursor_y += 32 if is_landscape else 36

    draw_context.line([(horizontal_margin, cursor_y), (canvas_width - horizontal_margin, cursor_y)], fill=60, width=2)
    cursor_y += 10

    footer_reserved = 62 if total_count > 0 else 28
    avail_list_height = (canvas_height - footer_reserved) - cursor_y
    visible_capacity = max(1, (avail_list_height + row_gap) // (row_height + row_gap))
    max_offset = max(0, total_count - visible_capacity)
    clamped_offset = max(0, min(int(scroll_offset), max_offset))
    visible_entries = all_entries[clamped_offset : clamped_offset + visible_capacity]

    if not visible_entries:
        empty_font = load_font(34, "serif")
        draw_context.text((horizontal_margin, cursor_y + 36), "No Startup To-Do tasks configured yet.", font=empty_font, fill=85)
    else:
        _draw_leaderboard_rows(
            draw_context=draw_context,
            entries=visible_entries,
            start_y=cursor_y,
            horizontal_margin=horizontal_margin,
            usable_width=usable_width,
            max_y=canvas_height - footer_reserved,
            is_landscape=is_landscape,
            global_offset=clamped_offset,
        )
        _draw_scroll_footer(
            draw_context=draw_context,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            horizontal_margin=horizontal_margin,
            clamped_offset=clamped_offset,
            shown_count=len(visible_entries),
            total_count=total_count,
            max_offset=max_offset,
            is_landscape=is_landscape,
        )

    return build_frame_pair(
        upright_canvas=canvas,
        orientation=orientation,
        delta_signature=None,
        recommended_poll_ms=15000,
        full_refresh_recommended=True,
    )


def _draw_scroll_footer(
    draw_context: ImageDraw.ImageDraw,
    canvas_width: int,
    canvas_height: int,
    horizontal_margin: int,
    clamped_offset: int,
    shown_count: int,
    total_count: int,
    max_offset: int,
    is_landscape: bool,
) -> None:
    """Draw compact pagination footer with visible range and Kindle scroll prompt."""
    footer_y = canvas_height - 46
    draw_context.line([(horizontal_margin, footer_y - 12), (canvas_width - horizontal_margin, footer_y - 12)], fill=175, width=1)
    font_hint = load_font(23 if is_landscape else 24, "mono")
    start_num = clamped_offset + 1
    end_num = clamped_offset + shown_count
    more_hint = "Swipe Up/Down or tap ^ / v" if max_offset > 0 else "End of queue"
    hint_line = f"Items {start_num}-{end_num} of {total_count}  |  {more_hint}"
    draw_context.text((horizontal_margin, footer_y), hint_line, font=font_hint, fill=75)


def _draw_leaderboard_rows(
    draw_context: ImageDraw.ImageDraw,
    entries: list[dict[str, object]],
    start_y: int,
    horizontal_margin: int,
    usable_width: int,
    max_y: int,
    is_landscape: bool,
    global_offset: int = 0,
) -> None:
    """Draw compact editorial checklist rows stopping cleanly before bottom bar."""
    row_height = 80 if is_landscape else 86
    row_gap = 2
    cursor_y = start_y

    for row_position, entry_item in enumerate(entries):
        if cursor_y + row_height > max_y:
            break
        _draw_single_board_row(
            draw_context=draw_context,
            entry_item=entry_item,
            global_index=global_offset + row_position,
            row_position=row_position,
            cursor_y=cursor_y,
            row_height=row_height,
            horizontal_margin=horizontal_margin,
            usable_width=usable_width,
            is_landscape=is_landscape,
        )
        cursor_y += row_height + row_gap


def _draw_single_board_row(
    draw_context: ImageDraw.ImageDraw,
    entry_item: dict[str, object],
    global_index: int,
    row_position: int,
    cursor_y: int,
    row_height: int,
    horizontal_margin: int,
    usable_width: int,
    is_landscape: bool,
) -> None:
    """Render one crisp minimalist task row with non-overlapping pill and refined typography."""
    font_rank = load_font(22 if is_landscape else 23, "mono")
    font_name = load_font(28 if is_landscape else 30, "bold")
    font_detail = load_font(20 if is_landscape else 21, "regular")
    font_score = load_font(21 if is_landscape else 22, "mono")
    font_delta = load_font(18 if is_landscape else 19, "mono")

    row_rank = int(entry_item.get("rank", global_index + 1))  # type: ignore[arg-type]
    row_name = str(entry_item.get("name", "Unknown"))
    row_score = str(entry_item.get("score", "0"))
    row_delta = str(entry_item.get("delta", ""))
    row_subtitle = str(entry_item.get("subtitle", ""))
    is_done = bool(entry_item.get("done", False)) or row_delta.upper() == "DONE"
    is_top_priority = (global_index == 0) and (not is_done)

    text_primary = 130 if is_done else 12
    text_secondary = 155 if is_done else 88

    if is_top_priority:
        draw_context.rectangle([horizontal_margin, cursor_y, horizontal_margin + usable_width, cursor_y + row_height - 2], fill=247)
        draw_context.rectangle([horizontal_margin, cursor_y + 8, horizontal_margin + 5, cursor_y + row_height - 10], fill=15)

    # Crisp vector checkbox + zero-padded rank index on the left
    box_x = horizontal_margin + 14
    box_y = cursor_y + 15
    box_size = 20
    if is_done:
        draw_context.rounded_rectangle([box_x, box_y, box_x + box_size, box_y + box_size], radius=4, fill=80)
        draw_context.line([(box_x + 4, box_y + 10), (box_x + 8, box_y + 15), (box_x + 16, box_y + 5)], fill=255, width=2)
    else:
        draw_context.rounded_rectangle([box_x, box_y, box_x + box_size, box_y + box_size], radius=4, outline=30, width=2)

    rank_text = f"{row_rank:02d}"
    draw_context.text((box_x + box_size + 12, cursor_y + 13), rank_text, font=font_rank, fill=95)

    # Right priority pill + subtle timeframe metadata in fixed reserved column
    pill_text = truncate_line_with_ellipsis(draw_context, row_score, font_score, 196)
    pill_box = draw_context.textbbox((0, 0), pill_text, font=font_score)
    pill_w = (pill_box[2] - pill_box[0]) + 18
    pill_x = horizontal_margin + usable_width - 10 - pill_w
    pill_fill = 235 if is_top_priority else 255
    draw_context.rounded_rectangle([pill_x, cursor_y + 10, pill_x + pill_w, cursor_y + 39], radius=8, fill=pill_fill, outline=170, width=1)
    draw_context.text((pill_x + 9, cursor_y + 13), pill_text, font=font_score, fill=35 if not is_done else 120)

    if row_delta:
        delta_box = draw_context.textbbox((0, 0), row_delta, font=font_delta)
        delta_x = horizontal_margin + usable_width - 12 - (delta_box[2] - delta_box[0])
        draw_context.text((delta_x, cursor_y + 46), row_delta, font=font_delta, fill=text_secondary)

    # Left-aligned task headline & detail strictly bounded before right badge column
    text_left_x = box_x + box_size + 52
    name_max_width = max(180, (pill_x - 22) - text_left_x)
    safe_name = truncate_line_with_ellipsis(draw_context, row_name, font_name, name_max_width)
    draw_context.text((text_left_x, cursor_y + 11), safe_name, font=font_name, fill=text_primary)
    if is_done:
        struck_box = draw_context.textbbox((text_left_x, cursor_y + 11), safe_name, font=font_name)
        strike_y = (struck_box[1] + struck_box[3]) // 2
        draw_context.line([(struck_box[0], strike_y), (struck_box[2], strike_y)], fill=125, width=2)

    if row_subtitle:
        sub_max_width = max(180, (horizontal_margin + usable_width - 110) - text_left_x)
        safe_detail = truncate_line_with_ellipsis(draw_context, row_subtitle, font_detail, sub_max_width)
        draw_context.text((text_left_x, cursor_y + 45), safe_detail, font=font_detail, fill=text_secondary)

    draw_context.line([(horizontal_margin + 12, cursor_y + row_height - 1), (horizontal_margin + usable_width - 12, cursor_y + row_height - 1)], fill=215, width=1)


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
    """Render a bold readable placeholder frame when a mode has no uploaded content yet."""
    canvas_width, canvas_height = resolve_canvas_dimensions(screen_width, screen_height, orientation)
    canvas = Image.new("L", (canvas_width, canvas_height), 255)
    draw_context = ImageDraw.Draw(canvas)
    horizontal_margin = 36
    usable_width = canvas_width - (horizontal_margin * 2)

    cursor_y = draw_header_bar(
        draw_context=draw_context,
        canvas_width=canvas_width,
        badge_text=f"KINDLE DESK HUB | {mode_name.upper()}",
        right_status_text=format_current_clock(),
        compact_vertical=(orientation != "portrait"),
    )

    font_title = load_font(60 if orientation != "portrait" else 68, "serif_bold")
    font_body = load_font(42 if orientation != "portrait" else 46, "serif")
    font_mono = load_font(32 if orientation != "portrait" else 34, "mono")

    for line_part in wrap_text_to_width(draw_context, headline, font_title, usable_width):
        draw_context.text((horizontal_margin, cursor_y + 28), line_part, font=font_title, fill=10)
        cursor_y += 74

    cursor_y += 32
    for body_part in wrap_text_to_width(draw_context, instruction_text, font_body, usable_width):
        draw_context.text((horizontal_margin, cursor_y), body_part, font=font_body, fill=70)
        cursor_y += 58

    cursor_y += 36
    draw_context.rounded_rectangle(
        [horizontal_margin, cursor_y, horizontal_margin + usable_width, cursor_y + 98],
        radius=14,
        fill=244,
        outline=180,
        width=2,
    )
    safe_url = truncate_line_with_ellipsis(draw_context, server_url, font_mono, usable_width - 40)
    draw_context.text((horizontal_margin + 20, cursor_y + 30), safe_url, font=font_mono, fill=15)

    return build_frame_pair(
        upright_canvas=canvas,
        orientation=orientation,
        delta_signature=None,
        recommended_poll_ms=5000,
        full_refresh_recommended=True,
    )
