"""Startup To-Do and list aggregation engine for Kindle Showcase / To-Do mode.

Supports manually managed local tasks (Startup To-Do list), live GitHub repository
rankings, or arbitrary external JSON API endpoints without dropping long task lists.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import httpx

from kindle_desk_hub.config import AppSettings
from kindle_desk_hub.state_store import StateStore, default_startup_todos

GITHUB_SEARCH_REPOS_URL = "https://api.github.com/search/repositories"


@dataclass(frozen=True)
class LeaderboardSnapshot:
    """Normalized To-Do or leaderboard data ready for rendering or web preview."""

    title: str
    subtitle: str
    source_label: str
    updated_label: str
    entries: list[dict[str, object]]


def normalize_todo_entry(raw_item: object, rank_index: int) -> dict[str, object]:
    """Normalize one To-Do or leaderboard item dict preserving full task metadata."""
    if not isinstance(raw_item, dict):
        return {
            "rank": rank_index,
            "name": str(raw_item or f"Task {rank_index}"),
            "score": "OPEN",
            "delta": "",
            "subtitle": "",
            "done": False,
        }

    is_done = bool(raw_item.get("done", False))
    raw_delta = str(raw_item.get("delta") or raw_item.get("change") or "").strip()
    if raw_item.get("done") is None and raw_delta.upper() == "DONE":
        is_done = True
    normalized_delta = "DONE" if is_done else (raw_delta or "OPEN")

    raw_rank = raw_item.get("rank", rank_index)
    try:
        parsed_rank = int(raw_rank)  # type: ignore[arg-type]
    except (ValueError, TypeError):
        parsed_rank = rank_index

    return {
        "rank": max(1, parsed_rank),
        "name": str(raw_item.get("name") or raw_item.get("title") or raw_item.get("username") or f"Task {rank_index}"),
        "score": str(raw_item.get("score") or raw_item.get("priority") or raw_item.get("tag") or "P1"),
        "delta": normalized_delta,
        "subtitle": str(raw_item.get("subtitle") or raw_item.get("detail") or raw_item.get("team") or ""),
        "done": is_done,
    }


def normalize_todo_entries(raw_entries: object) -> list[dict[str, object]]:
    """Normalize a complete task list without capping row count."""
    if not isinstance(raw_entries, list):
        return default_startup_todos()
    return [normalize_todo_entry(item, idx) for idx, item in enumerate(raw_entries, start=1)]


def clamp_board_scroll_offset(total_entries: int, scroll_offset: int, visible_rows: int = 5) -> int:
    """Clamp board scroll offset cleanly between 0 and max reachable top row index."""
    if total_entries <= 0:
        return 0
    max_offset = max(0, total_entries - max(1, visible_rows))
    return max(0, min(int(scroll_offset), max_offset))


def toggle_todo_item(entries: list[dict[str, object]], item_index: int) -> list[dict[str, object]]:
    """Return updated entries with completion status toggled at zero-based item_index."""
    normalized = normalize_todo_entries(entries)
    if item_index < 0 or item_index >= len(normalized):
        return normalized
    target = dict(normalized[item_index])
    next_done = not bool(target.get("done", False))
    target["done"] = next_done
    target["delta"] = "DONE" if next_done else "OPEN"
    normalized[item_index] = target
    return normalized


def add_todo_item(
    entries: list[dict[str, object]],
    name: str,
    priority: str = "P1",
    subtitle: str = "",
    prepend: bool = True,
) -> list[dict[str, object]]:
    """Insert or append a new Startup To-Do entry and re-number consecutive ranks."""
    normalized = normalize_todo_entries(entries)
    cleaned_name = name.strip()
    if not cleaned_name:
        return normalized
    new_item: dict[str, object] = {
        "rank": 1,
        "name": cleaned_name,
        "score": priority.strip() or "P1",
        "delta": "OPEN",
        "subtitle": subtitle.strip(),
        "done": False,
    }
    combined = ([new_item] + normalized) if prepend else (normalized + [new_item])
    for idx, row in enumerate(combined, start=1):
        row["rank"] = idx
    return combined


def update_todo_item(
    entries: list[dict[str, object]],
    item_index: int,
    name: str | None = None,
    priority: str | None = None,
    subtitle: str | None = None,
    done: bool | None = None,
) -> list[dict[str, object]]:
    """Edit title, priority, detail, or completion state of one task by zero-based index."""
    normalized = normalize_todo_entries(entries)
    if item_index < 0 or item_index >= len(normalized):
        return normalized
    target = dict(normalized[item_index])
    if name is not None and name.strip():
        target["name"] = name.strip()
    if priority is not None:
        target["score"] = priority.strip() or "P1"
    if subtitle is not None:
        target["subtitle"] = subtitle.strip()
    if done is not None:
        target["done"] = bool(done)
        target["delta"] = "DONE" if done else "OPEN"
    normalized[item_index] = target
    return normalized


def delete_todo_item(entries: list[dict[str, object]], item_index: int) -> list[dict[str, object]]:
    """Remove a task by zero-based index and re-number ranks cleanly."""
    normalized = normalize_todo_entries(entries)
    if item_index < 0 or item_index >= len(normalized):
        return normalized
    del normalized[item_index]
    for idx, row in enumerate(normalized, start=1):
        row["rank"] = idx
    return normalized


class LeaderboardService:
    """Fetches and caches leaderboard rows across custom, GitHub, and JSON URL sources."""

    def __init__(self, settings: AppSettings, state_store: StateStore, http_client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._state_store = state_store
        self._http_client = http_client
        self._lock = threading.RLock()
        self._cached_key: str = ""
        self._cached_at: float = 0.0
        self._cached_snapshot: LeaderboardSnapshot | None = None

    def invalidate_cache(self) -> None:
        """Clear cached external API leaderboard results after settings changes."""
        with self._lock:
            self._cached_at = 0.0
            self._cached_snapshot = None

    def get_snapshot(self) -> LeaderboardSnapshot:
        """Return the current normalized leaderboard snapshot."""
        runtime_state = self._state_store.snapshot()
        source_kind = runtime_state.leaderboard_source

        # Step 1: Serve custom Startup To-Do or local JSON entries immediately with full rows.
        if source_kind == "custom":
            normalized_rows = normalize_todo_entries(runtime_state.leaderboard_entries)
            open_count = sum(1 for row in normalized_rows if not row.get("done"))
            return LeaderboardSnapshot(
                title=runtime_state.leaderboard_title or "BAIS Startup To-Do",
                subtitle=runtime_state.leaderboard_subtitle or "Prioritized Execution Queue",
                source_label=f"TODO ({open_count}/{len(normalized_rows)})",
                updated_label=time.strftime("%H:%M"),
                entries=normalized_rows,
            )

        # Step 2: Check 60-second cache for external GitHub or JSON URL sources.
        cache_key = f"{source_kind}|{runtime_state.leaderboard_github_query}|{runtime_state.leaderboard_json_url}"
        with self._lock:
            if self._cached_snapshot is not None and self._cached_key == cache_key and (time.time() - self._cached_at) < 60.0:
                return self._cached_snapshot

        # Step 3: Fetch fresh remote leaderboard data with graceful error fallback.
        if source_kind == "github":
            fresh_snapshot = self._fetch_github_leaderboard(
                query=runtime_state.leaderboard_github_query or "stars:>5000",
                title=runtime_state.leaderboard_title,
            )
        else:
            fresh_snapshot = self._fetch_json_url_leaderboard(
                json_url=runtime_state.leaderboard_json_url,
                title=runtime_state.leaderboard_title,
                subtitle=runtime_state.leaderboard_subtitle,
            )

        with self._lock:
            self._cached_key = cache_key
            self._cached_at = time.time()
            self._cached_snapshot = fresh_snapshot
        return fresh_snapshot

    def _run_get(self, url: str, headers: dict[str, str] | None = None, params: dict[str, object] | None = None) -> httpx.Response:
        """Execute an HTTP GET using injected test client or short-lived httpx.Client."""
        if self._http_client is not None:
            return self._http_client.get(url, headers=headers, params=params, timeout=10.0)
        with httpx.Client(timeout=10.0) as local_client:
            return local_client.get(url, headers=headers, params=params)

    def _fetch_github_leaderboard(self, query: str, title: str) -> LeaderboardSnapshot:
        """Query GitHub Search API and rank top repositories by stars."""
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "KindleDeskHub/0.1"}
        if self._settings.github_api_token:
            headers["Authorization"] = f"Bearer {self._settings.github_api_token}"

        try:
            response = self._run_get(
                GITHUB_SEARCH_REPOS_URL,
                headers=headers,
                params={"q": query, "sort": "stars", "order": "desc", "per_page": 9},
            )
            response.raise_for_status()
            items = response.json().get("items") or []
            rows: list[dict[str, object]] = []
            for idx, repo_item in enumerate(items[:9], start=1):
                stars = int(repo_item.get("stargazers_count", 0))
                forks = int(repo_item.get("forks_count", 0))
                language = str(repo_item.get("language") or "Code")
                rows.append(
                    {
                        "rank": idx,
                        "name": str(repo_item.get("full_name", "repo")),
                        "score": f"{stars:,} *",
                        "delta": f"{forks:,} forks",
                        "subtitle": f"{language}  |  {str(repo_item.get('description') or '')[:48]}",
                    }
                )
            return LeaderboardSnapshot(
                title=title or "GitHub Stars Leaderboard",
                subtitle=f"Query: {query}",
                source_label="GITHUB",
                updated_label=time.strftime("%H:%M"),
                entries=rows,
            )
        except (httpx.HTTPError, ValueError, TypeError) as fetch_error:
            return LeaderboardSnapshot(
                title=title or "GitHub Leaderboard",
                subtitle=f"Query failed: {fetch_error}",
                source_label="GITHUB",
                updated_label="ERR",
                entries=[],
            )

    def _fetch_json_url_leaderboard(self, json_url: str, title: str, subtitle: str) -> LeaderboardSnapshot:
        """Fetch an arbitrary JSON array or {entries/items/leaderboard} payload."""
        if not json_url:
            return LeaderboardSnapshot(
                title=title or "External JSON Leaderboard",
                subtitle="Set a JSON URL in Studio to populate live rows.",
                source_label="JSON",
                updated_label="--:--",
                entries=[],
            )

        try:
            response = self._run_get(json_url, headers={"User-Agent": "KindleDeskHub/0.1"})
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, list):
                raw_rows = payload
            else:
                raw_rows = payload.get("entries") or payload.get("items") or payload.get("leaderboard") or []

            normalized_rows: list[dict[str, object]] = []
            for idx, item in enumerate(raw_rows[:25], start=1):
                if not isinstance(item, dict):
                    continue
                normalized_rows.append(
                    {
                        "rank": int(item.get("rank", idx)),
                        "name": str(item.get("name") or item.get("username") or item.get("title") or f"Entry {idx}"),
                        "score": str(item.get("score") or item.get("points") or item.get("value") or "0"),
                        "delta": str(item.get("delta") or item.get("change") or ""),
                        "subtitle": str(item.get("subtitle") or item.get("team") or item.get("detail") or ""),
                    }
                )
            return LeaderboardSnapshot(
                title=str(payload.get("title", title)) if isinstance(payload, dict) else title,
                subtitle=str(payload.get("subtitle", subtitle)) if isinstance(payload, dict) else subtitle,
                source_label="JSON",
                updated_label=time.strftime("%H:%M"),
                entries=normalized_rows,
            )
        except (httpx.HTTPError, ValueError, TypeError) as fetch_error:
            return LeaderboardSnapshot(
                title=title or "External JSON Leaderboard",
                subtitle=f"Error fetching URL: {fetch_error}",
                source_label="JSON",
                updated_label="ERR",
                entries=[],
            )
