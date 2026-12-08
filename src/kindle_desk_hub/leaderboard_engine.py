"""Leaderboard aggregation and normalization for the Kindle Showcase mode.

Supports manually managed local JSON entries, live GitHub repository rankings,
or arbitrary external JSON API endpoints.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import httpx

from kindle_desk_hub.config import AppSettings
from kindle_desk_hub.state_store import StateStore

GITHUB_SEARCH_REPOS_URL = "https://api.github.com/search/repositories"


@dataclass(frozen=True)
class LeaderboardSnapshot:
    """Normalized leaderboard data ready for rendering or web preview."""

    title: str
    subtitle: str
    source_label: str
    updated_label: str
    entries: list[dict[str, object]]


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

        # Step 1: Serve custom user entries immediately with zero external network calls.
        if source_kind == "custom":
            return LeaderboardSnapshot(
                title=runtime_state.leaderboard_title,
                subtitle=runtime_state.leaderboard_subtitle,
                source_label="LOCAL",
                updated_label=time.strftime("%H:%M"),
                entries=list(runtime_state.leaderboard_entries),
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
            for idx, item in enumerate(raw_rows[:9], start=1):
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
