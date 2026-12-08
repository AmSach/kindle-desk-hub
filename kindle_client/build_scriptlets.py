"""Generate Kindle Library Scriptlet (.sh) launchers with embedded PNG cover icons.

Each generated scriptlet follows KindleModding SH_Integration header conventions
(# Name, # Author, # Icon base64 PNG, # DontUseFBInk) and uses strict LF endings.
"""

from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image, ImageDraw

from kindle_desk_hub.e_ink_renderer import load_font, wrap_text_to_width


def render_scriptlet_cover_b64(badge: str, title: str, subtitle: str) -> str:
    """Create a crisp 320x480 monochrome e-ink cover icon encoded as base64 PNG."""
    # Step 1: Draw a clean framed cover matching Paperwhite library grid proportions.
    cover = Image.new("L", (320, 480), 248)
    draw_context = ImageDraw.Draw(cover)
    draw_context.rounded_rectangle([14, 14, 306, 466], radius=16, fill=255, outline=25, width=4)
    draw_context.rounded_rectangle([26, 28, 294, 90], radius=10, fill=20)

    badge_font = load_font(22, "bold")
    title_font = load_font(34, "bold")
    sub_font = load_font(22, "regular")

    draw_context.text((40, 46), badge.upper(), font=badge_font, fill=250)

    cursor_y = 135
    for line_part in wrap_text_to_width(draw_context, title, title_font, 252):
        draw_context.text((34, cursor_y), line_part, font=title_font, fill=10)
        cursor_y += 44

    draw_context.line([(34, 340), (286, 340)], fill=180, width=2)
    sub_y = 360
    for sub_part in wrap_text_to_width(draw_context, subtitle, sub_font, 252)[:3]:
        draw_context.text((34, sub_y), sub_part, font=sub_font, fill=80)
        sub_y += 30

    # Step 2: Encode grayscale PNG into standard base64 string without newlines.
    buffer = io.BytesIO()
    cover.save(buffer, format="PNG", optimize=True)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def build_scriptlet_file(
    output_path: Path,
    app_name: str,
    author: str,
    badge: str,
    subtitle: str,
    exec_command: str,
) -> None:
    """Write a complete SH_Integration scriptlet with pure LF line endings."""
    icon_b64 = render_scriptlet_cover_b64(badge=badge, title=app_name, subtitle=subtitle)
    script_body = (
        "#!/bin/sh\n"
        f"# Name: {app_name}\n"
        f"# Author: {author}\n"
        f"# Icon: data:image/png;base64,{icon_b64}\n"
        "# DontUseFBInk\n"
        f"{exec_command}\n"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(script_body.encode("utf-8"))


def generate_all_scriptlets(documents_dir: Path) -> list[Path]:
    """Generate 1-tap Kindle Library launchers for every Desk Hub mode and tool."""
    specs = [
        (
            "Spotify Lyrics.sh",
            "Spotify Lyrics",
            "DeskHub",
            "LIVE LYRICS",
            "Realtime Spotify lyrics + clock on Wi-Fi",
            "exec sh /mnt/us/desk_hub/desk_hub_pull.sh spotify",
        ),
        (
            "Table Clock.sh",
            "Table Clock",
            "DeskHub",
            "DESK CLOCK",
            "Oversized standby clock (works online or offline)",
            "exec sh /mnt/us/desk_hub/desk_hub_clock.sh",
        ),
        (
            "Desk Lamp.sh",
            "Desk Lamp",
            "DeskHub",
            "FRONT LIGHT",
            "Pure white screen + 24/24 brightness (offline)",
            "exec sh /mnt/us/desk_hub/desk_lamp.sh",
        ),
        (
            "Leaderboard.sh",
            "Leaderboard",
            "DeskHub",
            "SHOWCASE",
            "Custom, GitHub Stars, or live JSON rankings",
            "exec sh /mnt/us/desk_hub/desk_hub_pull.sh leaderboard",
        ),
        (
            "Hosted PNGs.sh",
            "Hosted PNGs",
            "DeskHub",
            "IMAGE HOST",
            "Show uploaded PNGs or auto-slideshow from PC",
            "exec sh /mnt/us/desk_hub/desk_hub_pull.sh png",
        ),
        (
            "PC PDF Streamer.sh",
            "PC PDF Stream",
            "DeskHub",
            "WI-FI PDF",
            "View PC PDF pages wirelessly on Kindle",
            "exec sh /mnt/us/desk_hub/desk_hub_pull.sh pdf",
        ),
        (
            "Rotate Landscape.sh",
            "Toggle Landscape",
            "DeskHub",
            "ORIENTATION",
            "Switch Portrait <-> Landscape on PC hub",
            "exec sh /mnt/us/desk_hub/toggle_orientation.sh",
        ),
        (
            "Kindle Desk Hub.sh",
            "Kindle Desk Hub",
            "DeskHub",
            "RESUME HUB",
            "Resume whatever mode is active in Studio",
            "exec sh /mnt/us/desk_hub/desk_hub_pull.sh",
        ),
        (
            "Kindle Push Port 8080.sh",
            "Wireless Receiver :8080",
            "DeskHub",
            "OPEN PORT 8080",
            "Accepts direct PNG pushes from PC Studio",
            "exec sh /mnt/us/desk_hub/desk_hub_push_launcher.sh",
        ),
        (
            "KOReader.sh",
            "KOReader",
            "KOReader",
            "BOOKS & PDF",
            "EPUB, PDF & Wireless OPDS Library",
            "exec sh /mnt/us/desk_hub/koreader_launcher.sh",
        ),
        (
            "Kindle SSH 2222.sh",
            "Kindle SSH (:2222)",
            "DeskHub",
            "DROPBEAR SSH",
            "Toggle wireless SSH server on port 2222",
            "exec sh /mnt/us/desk_hub/ssh_server_launcher.sh",
        ),
    ]
    created_paths: list[Path] = []
    for filename, app_name, author, badge, subtitle, exec_cmd in specs:
        target = documents_dir / filename
        build_scriptlet_file(
            output_path=target,
            app_name=app_name,
            author=author,
            badge=badge,
            subtitle=subtitle,
            exec_command=exec_cmd,
        )
        created_paths.append(target)
    return created_paths
