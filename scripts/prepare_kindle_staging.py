"""Download official Kindle packages (if absent) and build ready-to-copy USB folders.

Creates two clean staging directories inside kindle_staging/:
1. 1_COPY_TO_KINDLE_FOR_WINTERBREAK/ -> Copy to Kindle root before running WinterBreak.
2. 2_COPY_TO_KINDLE_AFTER_JAILBREAK/ -> Copy to Kindle root after WinterBreak succeeds.
"""

from __future__ import annotations

import json
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from kindle_client.build_scriptlets import generate_all_scriptlets  # noqa: E402
from kindle_desk_hub.config import AppSettings, detect_local_lan_ip  # noqa: E402
from kindle_desk_hub.state_store import StateStore  # noqa: E402

WINTERBREAK_URL = "https://github.com/KindleModding/WinterBreak/releases/download/v2.1.0/WinterBreak.tar.gz"
KOREADER_PW2_URL = "https://github.com/koreader/koreader/releases/download/v2026.07.1/koreader-kindlepw2-v2026.07.1.zip"

FONT_FILES_TO_STAGE = (
    "georgia.ttf",
    "georgiab.ttf",
    "georgiai.ttf",
    "CascadiaMono.ttf",
)


def ensure_archive_downloaded(url: str, destination: Path) -> Path:
    """Download archive from official GitHub release if not already cached locally."""
    if destination.is_file() and destination.stat().st_size > 10000:
        print(f"[OK] Using cached archive: {destination.name} ({destination.stat().st_size:,} bytes)")
        return destination

    destination.parent.mkdir(parents=True, exist_ok=True)
    print(f"[DL] Fetching {url} -> {destination}")
    request = urllib.request.Request(url, headers={"User-Agent": "KindleDeskHub/0.1"})
    with urllib.request.urlopen(request, timeout=120) as response, destination.open("wb") as out_file:
        shutil.copyfileobj(response, out_file)
    print(f"[OK] Downloaded {destination.name} ({destination.stat().st_size:,} bytes)")
    return destination


def extract_tar_gz_safe(archive_path: Path, target_dir: Path) -> None:
    """Extract tar.gz cleanly into target_dir preserving hidden dotfiles."""
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    with tarfile.open(archive_path, "r:gz") as tar_handle:
        tar_handle.extractall(path=target_dir, filter="data")


def copy_with_lf_endings(source_path: Path, dest_path: Path) -> None:
    """Copy shell or Lua script forcing Unix LF line endings for Kindle /bin/sh."""
    raw_bytes = source_path.read_bytes().replace(b"\r\n", b"\n")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(raw_bytes)


def stage_desk_hub_fonts(fonts_dest_dir: Path) -> None:
    """Copy classy Georgia serif & CascadiaMono TTFs onto Kindle staging folder."""
    fonts_dest_dir.mkdir(parents=True, exist_ok=True)
    win_fonts = Path("C:/Windows/Fonts")
    for font_filename in FONT_FILES_TO_STAGE:
        source_font = win_fonts / font_filename
        if source_font.is_file():
            shutil.copy2(source_font, fonts_dest_dir / font_filename)


def write_standalone_spotify_auth(desk_hub_dir: Path, settings: AppSettings) -> None:
    """Write standalone spotify_auth.json for Kindle Wi-Fi execution."""
    runtime_state = StateStore(settings).snapshot()
    auth_payload = {
        "client_id": runtime_state.spotify_client_id,
        "client_secret": runtime_state.spotify_client_secret,
        "access_token": runtime_state.spotify_access_token,
        "refresh_token": runtime_state.spotify_refresh_token,
        "expires_at": int(runtime_state.spotify_token_expires_at or 0),
        "sp_dc": runtime_state.spotify_sp_dc_cookie,
    }
    (desk_hub_dir / "spotify_auth.json").write_bytes(json.dumps(auth_payload, indent=2).encode("utf-8"))


def build_staging_bundles() -> None:
    """Build Stage 1 (WinterBreak) and Stage 2 (KOReader + Desk Hub) USB copy bundles."""
    settings = AppSettings.from_root(PROJECT_ROOT)
    downloads_dir = PROJECT_ROOT / "kindle_downloads"
    staging_root = PROJECT_ROOT / "kindle_staging"
    stage_1_dir = staging_root / "1_COPY_TO_KINDLE_FOR_WINTERBREAK"
    stage_2_dir = staging_root / "2_COPY_TO_KINDLE_AFTER_JAILBREAK"

    # Step 1: Ensure official WinterBreak v2.1.0 and KOReader kindlepw2 v2026.07.1 archives exist.
    winterbreak_tar = ensure_archive_downloaded(WINTERBREAK_URL, downloads_dir / "WinterBreak.tar.gz")
    koreader_zip = ensure_archive_downloaded(KOREADER_PW2_URL, downloads_dir / "koreader-kindlepw2-v2026.07.1.zip")

    # Step 2: Populate Stage 1 with exact extracted WinterBreak files including .active_content_sandbox.
    extract_tar_gz_safe(winterbreak_tar, stage_1_dir)
    sandbox_dir = stage_1_dir / ".active_content_sandbox"
    if not sandbox_dir.is_dir():
        raise RuntimeError(f"Expected {sandbox_dir} after extracting WinterBreak.tar.gz")
    print(f"[OK] Stage 1 ready at: {stage_1_dir}")

    # Step 3: Populate Stage 2 with KOReader (kindlepw2), standalone Lua runtime, fonts, and scriptlets.
    if stage_2_dir.exists():
        shutil.rmtree(stage_2_dir)
    stage_2_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(koreader_zip, "r") as zip_handle:
        zip_handle.extractall(stage_2_dir)

    desk_hub_dir = stage_2_dir / "desk_hub"
    client_source_dir = PROJECT_ROOT / "kindle_client"
    for script_name in (
        "desk_os.lua",
        "desk_os_launcher.sh",
        "desk_hub_pull.sh",
        "desk_hub_clock.sh",
        "desk_lamp.sh",
        "desk_hub_touch.lua",
        "desk_hub_standalone.lua",
        "toggle_orientation.sh",
        "desk_hub_push_launcher.sh",
        "desk_hub_push_receiver.lua",
        "koreader_launcher.sh",
        "ssh_server_launcher.sh",
    ):
        copy_with_lf_endings(client_source_dir / script_name, desk_hub_dir / script_name)

    stage_desk_hub_fonts(desk_hub_dir / "fonts")
    stage_desk_hub_fonts(stage_2_dir / "koreader" / "fonts" / "desk_hub")
    write_standalone_spotify_auth(desk_hub_dir, settings)

    lan_ip = detect_local_lan_ip()
    config_text = (
        "# Auto-generated Kindle Desk Hub configuration\n"
        f'SERVER_URL="http://{lan_ip}:{settings.port}"\n'
    )
    (desk_hub_dir / "config.sh").write_bytes(config_text.encode("utf-8"))

    documents_dir = stage_2_dir / "documents"
    scriptlets = generate_all_scriptlets(documents_dir)
    print(f"[OK] Stage 2 ready at: {stage_2_dir}")
    print(f"     Detected PC LAN URL: http://{lan_ip}:{settings.port}")
    print(f"     Generated {len(scriptlets)} Library Scriptlets in {documents_dir}")


if __name__ == "__main__":
    build_staging_bundles()
