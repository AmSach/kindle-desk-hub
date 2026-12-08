"""Configuration loading and path resolution for Kindle Desk Hub.

Reads environment variables and an optional local .env file without storing
secrets inside version-controlled source files.
"""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SCREEN_WIDTH = 1072
DEFAULT_SCREEN_HEIGHT = 1448
DEFAULT_SERVER_PORT = 8787
DEFAULT_KINDLE_PUSH_PORT = 8080


def load_dotenv_file(dotenv_path: Path) -> None:
    """Load key=value pairs from a .env file into os.environ when unset."""
    # Step 1: Return early if no local .env file exists yet.
    if not dotenv_path.is_file():
        return

    # Step 2: Parse simple KEY=VALUE lines while ignoring comments and blanks.
    raw_lines = dotenv_path.read_text(encoding="utf-8").splitlines()
    for raw_line in raw_lines:
        cleaned_line = raw_line.strip()
        if not cleaned_line or cleaned_line.startswith("#") or "=" not in cleaned_line:
            continue
        env_key, env_value = cleaned_line.split("=", 1)
        normalized_key = env_key.strip()
        normalized_value = env_value.strip().strip('"').strip("'")
        if normalized_key and normalized_key not in os.environ:
            os.environ[normalized_key] = normalized_value


def detect_local_lan_ip() -> str:
    """Detect the active LAN IPv4 address for Kindle Wi-Fi URLs."""
    # Step 1: Probe routing table without sending actual packets over UDP.
    probe_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe_socket.connect(("8.8.8.8", 80))
        return str(probe_socket.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    finally:
        probe_socket.close()


def detect_all_lan_ipv4s() -> list[str]:
    """Return active LAN and hotspot IPv4 addresses sorted with the primary route first."""
    primary_ip = detect_local_lan_ip()
    discovered: list[str] = []
    if primary_ip and not primary_ip.startswith("127."):
        discovered.append(primary_ip)

    try:
        addr_infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        for info in addr_infos:
            candidate_ip = str(info[4][0])
            if candidate_ip.startswith(("127.", "169.254.")):
                continue
            if candidate_ip not in discovered:
                discovered.append(candidate_ip)
    except OSError:
        pass

    return discovered or [primary_ip]


@dataclass(frozen=True)
class AppSettings:
    """Immutable application settings and filesystem directory paths."""

    project_root: Path
    data_dir: Path
    hosted_pngs_dir: Path
    pdfs_dir: Path
    cache_dir: Path
    runtime_config_path: Path
    host: str
    port: int
    kindle_push_port: int
    screen_width: int
    screen_height: int
    default_kindle_ip: str
    spotify_client_id: str
    spotify_client_secret: str
    spotify_redirect_uri: str
    spotify_refresh_token: str
    spotify_access_token: str
    spotify_sp_dc_cookie: str
    github_api_token: str

    @classmethod
    def from_root(cls, project_root: Path | None = None) -> "AppSettings":
        """Build AppSettings anchored at project_root and ensure data directories exist."""
        # Step 1: Resolve project root relative to src/kindle_desk_hub/config.py.
        resolved_root = project_root or Path(__file__).resolve().parents[2]
        load_dotenv_file(resolved_root / ".env")

        # Step 2: Ensure persistent runtime subdirectories exist before serving requests.
        data_dir = resolved_root / "data"
        hosted_pngs_dir = data_dir / "hosted_pngs"
        pdfs_dir = data_dir / "pdfs"
        cache_dir = data_dir / "cache"
        for target_dir in (data_dir, hosted_pngs_dir, pdfs_dir, cache_dir):
            target_dir.mkdir(parents=True, exist_ok=True)

        # Step 3: Parse network and credential fields with explicit safe bounds.
        parsed_port = int(os.environ.get("KINDLE_HUB_PORT", str(DEFAULT_SERVER_PORT)))
        parsed_push_port = int(os.environ.get("KINDLE_PUSH_PORT", str(DEFAULT_KINDLE_PUSH_PORT)))
        parsed_width = int(os.environ.get("KINDLE_SCREEN_WIDTH", str(DEFAULT_SCREEN_WIDTH)))
        parsed_height = int(os.environ.get("KINDLE_SCREEN_HEIGHT", str(DEFAULT_SCREEN_HEIGHT)))

        return cls(
            project_root=resolved_root,
            data_dir=data_dir,
            hosted_pngs_dir=hosted_pngs_dir,
            pdfs_dir=pdfs_dir,
            cache_dir=cache_dir,
            runtime_config_path=data_dir / "runtime_config.json",
            host=os.environ.get("KINDLE_HUB_HOST", "0.0.0.0"),
            port=parsed_port,
            kindle_push_port=parsed_push_port,
            screen_width=parsed_width,
            screen_height=parsed_height,
            default_kindle_ip=os.environ.get("KINDLE_DEVICE_IP", "").strip(),
            spotify_client_id=os.environ.get("SPOTIFY_CLIENT_ID", "").strip(),
            spotify_client_secret=os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip(),
            spotify_redirect_uri=os.environ.get(
                "SPOTIFY_REDIRECT_URI",
                f"http://127.0.0.1:{parsed_port}/api/spotify/callback",
            ).strip(),
            spotify_refresh_token=os.environ.get("SPOTIFY_REFRESH_TOKEN", "").strip(),
            spotify_access_token=os.environ.get("SPOTIFY_ACCESS_TOKEN", "").strip(),
            spotify_sp_dc_cookie=os.environ.get("SPOTIFY_SP_DC_COOKIE", "").strip(),
            github_api_token=os.environ.get("GITHUB_API_TOKEN", "").strip(),
        )
