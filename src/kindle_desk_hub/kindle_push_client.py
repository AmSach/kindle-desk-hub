"""Direct HTTP push client targeting the Kindle wireless push receiver (port 8080)."""

from __future__ import annotations

from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class PushResult:
    """Outcome summary from pushing a frame or command directly to the Kindle."""

    ok: bool
    status_code: int
    message: str


def push_png_to_kindle(
    kindle_ip: str,
    kindle_port: int,
    png_bytes: bytes,
    full_refresh: bool = True,
    http_client: httpx.Client | None = None,
) -> PushResult:
    """POST encoded 1072x1448 PNG bytes directly to the Kindle port 8080 receiver."""
    cleaned_ip = kindle_ip.strip()
    if not cleaned_ip:
        return PushResult(ok=False, status_code=0, message="Kindle IP address is not configured.")

    target_url = f"http://{cleaned_ip}:{kindle_port}/display"
    params = {"full": "1" if full_refresh else "0"}
    headers = {"Content-Type": "image/png"}

    try:
        if http_client is not None:
            response = http_client.post(target_url, params=params, content=png_bytes, headers=headers, timeout=8.0)
        else:
            with httpx.Client(timeout=8.0) as local_client:
                response = local_client.post(target_url, params=params, content=png_bytes, headers=headers)
        if response.status_code < 300:
            return PushResult(ok=True, status_code=response.status_code, message="Frame delivered to Kindle.")
        return PushResult(ok=False, status_code=response.status_code, message=f"Kindle returned HTTP {response.status_code}.")
    except httpx.HTTPError as push_error:
        return PushResult(ok=False, status_code=0, message=f"Failed to reach Kindle at {cleaned_ip}:{kindle_port} ({push_error}).")


def set_kindle_frontlight(
    kindle_ip: str,
    kindle_port: int,
    level: int,
    http_client: httpx.Client | None = None,
) -> PushResult:
    """Set PW3 frontlight intensity (0 to 24) via the Kindle port 8080 receiver."""
    cleaned_ip = kindle_ip.strip()
    if not cleaned_ip:
        return PushResult(ok=False, status_code=0, message="Kindle IP address is not configured.")

    clamped_level = min(24, max(0, level))
    target_url = f"http://{cleaned_ip}:{kindle_port}/brightness"
    try:
        if http_client is not None:
            response = http_client.post(target_url, params={"level": str(clamped_level)}, timeout=5.0)
        else:
            with httpx.Client(timeout=5.0) as local_client:
                response = local_client.post(target_url, params={"level": str(clamped_level)})
        if response.status_code < 300:
            return PushResult(ok=True, status_code=response.status_code, message=f"Frontlight set to {clamped_level}/24.")
        return PushResult(ok=False, status_code=response.status_code, message=f"Kindle returned HTTP {response.status_code}.")
    except httpx.HTTPError as push_error:
        return PushResult(ok=False, status_code=0, message=f"Failed to reach Kindle ({push_error}).")
