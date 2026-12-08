"""Tests for leaderboard normalization across local, GitHub, and external JSON sources."""

from __future__ import annotations

from pathlib import Path

import httpx

from kindle_desk_hub.config import AppSettings
from kindle_desk_hub.leaderboard_engine import LeaderboardService
from kindle_desk_hub.state_store import StateStore


def test_github_and_json_url_leaderboards(tmp_path: Path) -> None:
    """Leaderboard service normalizes both GitHub Search API and custom JSON feeds."""
    settings = AppSettings.from_root(tmp_path)
    store = StateStore(settings)

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if "api.github.com/search/repositories" in url_str:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "full_name": "koreader/koreader",
                            "stargazers_count": 21500,
                            "forks_count": 1600,
                            "language": "Lua",
                            "description": "An ebook reader application",
                        }
                    ]
                },
            )
        if "example.com/board.json" in url_str:
            return httpx.Response(
                200,
                json={
                    "title": "Hackathon Standings",
                    "entries": [
                        {"rank": 1, "name": "Team Paperwhite", "score": "99.4", "delta": "+4.2", "subtitle": "Hardware"},
                    ],
                },
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    service = LeaderboardService(settings=settings, state_store=store, http_client=mock_client)

    store.update(leaderboard_source="github", leaderboard_github_query="koreader")
    github_board = service.get_snapshot()
    assert github_board.source_label == "GITHUB"
    assert github_board.entries[0]["name"] == "koreader/koreader"
    assert "21,500" in str(github_board.entries[0]["score"])

    service.invalidate_cache()
    store.update(leaderboard_source="json_url", leaderboard_json_url="https://example.com/board.json")
    json_board = service.get_snapshot()
    assert json_board.source_label == "JSON"
    assert json_board.title == "Hackathon Standings"
    assert json_board.entries[0]["name"] == "Team Paperwhite"
