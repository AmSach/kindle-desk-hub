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


def test_startup_todo_defaults_crud_scroll_and_migration(tmp_path: Path) -> None:
    """Default board starts with prioritized BAIS Startup To-Dos, supports CRUD, and migrates old demo rows."""
    import json
    from kindle_desk_hub.leaderboard_engine import (
        add_todo_item,
        clamp_board_scroll_offset,
        delete_todo_item,
        toggle_todo_item,
    )

    settings = AppSettings.from_root(tmp_path)
    store = StateStore(settings)
    service = LeaderboardService(settings=settings, state_store=store)

    snapshot = service.get_snapshot()
    assert snapshot.title == "Startup To-Do"
    assert snapshot.source_label.startswith("TODO")
    assert len(snapshot.entries) == 16
    assert "P0" in str(snapshot.entries[0]["score"])
    assert "Sprint 12" in str(snapshot.entries[-1]["name"])

    added = add_todo_item(snapshot.entries, "Ship v6.2 To-Do Sync", priority="P0 | Urgent", subtitle="PW3")
    assert len(added) == 17
    assert added[0]["name"] == "Ship v6.2 To-Do Sync"

    toggled = toggle_todo_item(added, 0)
    assert toggled[0]["done"] is True
    assert toggled[0]["delta"] == "DONE"

    deleted = delete_todo_item(toggled, 0)
    assert len(deleted) == 16
    assert clamp_board_scroll_offset(16, 99, visible_rows=5) == 11
    assert clamp_board_scroll_offset(16, -4, visible_rows=5) == 0

    # Verify automatic one-time migration of old 4-row demo config files
    legacy_cfg = {
        "leaderboard_title": "Today & Sprint Focus",
        "leaderboard_subtitle": "Stay sharp, ship what moves the needle",
        "leaderboard_entries": [
            {"rank": 1, "name": "Kindle PW3 Hub", "score": "1,448 pts", "delta": "+12%", "subtitle": "300 PPI"},
            {"rank": 2, "name": "Spotify Sync Engine", "score": "1,190 pts", "delta": "+8%", "subtitle": "LRCLIB"},
            {"rank": 3, "name": "KOReader Wireless", "score": "980 pts", "delta": "+5%", "subtitle": "OPDS"},
            {"rank": 4, "name": "Push Receiver 8080", "score": "845 pts", "delta": "+3%", "subtitle": "FBInk"},
        ],
    }
    legacy_settings = AppSettings.from_root(tmp_path / "legacy_cfg")
    legacy_settings.runtime_config_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_settings.runtime_config_path.write_text(json.dumps(legacy_cfg), encoding="utf-8")
    migrated = StateStore(legacy_settings).snapshot()
    assert len(migrated.leaderboard_entries) == 16
    assert migrated.leaderboard_title == "Startup To-Do"
    assert "todo.txt" in migrated.leaderboard_subtitle
