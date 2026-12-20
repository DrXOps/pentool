"""CollabScreen — the OAST collaborator tab (design §5–§6).

What is pinned here is what a user can see: the two counters start at zero, they come
from the project settings key ``oast_counters`` when it exists, and an interactions
batch turns into table rows with the six columns the design asks for. The polling half
is exercised through the seam the screen offers on purpose — ``_poll`` and the pure
helpers — so no test reaches the network.
"""

from __future__ import annotations

import json

from textual.app import App, ComposeResult
from textual.widgets import DataTable, Static

from pentool.tui.screens.collab.screen import (
    COLUMNS,
    COUNTERS_KEY,
    CollabScreen,
    format_ts,
    parse_counters,
    row_values,
)


class _CollabHost(App[None]):
    def compose(self) -> ComposeResult:
        yield CollabScreen(id="screen-collab")


async def _mounted():
    """Run the host app; yields the pilot and the screen (caller keeps the app open)."""
    app = _CollabHost()
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        await pilot.pause()
        yield pilot, app.query_one("#screen-collab", CollabScreen)


def test_counters_start_at_zero_with_no_data() -> None:
    """An empty project shows 0 / 0 and an empty table — not a traceback."""
    import asyncio

    async def _run() -> tuple[str, str, int]:
        async for _pilot, screen in _mounted():
            return (
                str(screen.query_one("#collab-sent", Static).render()),
                str(screen.query_one("#collab-received", Static).render()),
                screen.query_one("#collab-table", DataTable).row_count,
            )
        raise AssertionError("screen never mounted")

    sent, received, rows = asyncio.run(_run())
    assert sent == "Sent: 0"
    assert received == "Received: 0"
    assert rows == 0


def test_counters_are_parsed_from_the_project_settings_json() -> None:
    """``oast_counters`` is the source of the two labels (missing/bad JSON → zeros)."""
    assert parse_counters(None) == (0, 0)
    assert parse_counters("") == (0, 0)
    assert parse_counters("{not json") == (0, 0)
    assert parse_counters("[1, 2]") == (0, 0), "a non-object value is not a counter pair"
    assert parse_counters(json.dumps({"sent": 7, "received": 3})) == (7, 3)
    assert parse_counters(json.dumps({"sent": "12"})) == (12, 0), "a stringified count is tolerated"
    assert parse_counters(json.dumps({"sent": -5, "received": None})) == (0, 0)


async def test_counts_from_the_project_settings_reach_the_screen(monkeypatch) -> None:
    """The screen reads the setting through the service façade, not the schema."""
    from pentool.services import project_settings

    async def _fake_get_setting(db_path: str, key: str, default: str | None = None) -> str | None:
        assert key == COUNTERS_KEY, "the screen asked for a different project setting"
        return json.dumps({"sent": 4, "received": 9})

    monkeypatch.setattr(project_settings, "get_setting", _fake_get_setting)
    monkeypatch.setattr(CollabScreen, "_get_db_path", lambda _self: "project.db")
    monkeypatch.setattr(CollabScreen, "_oast_enabled", lambda _self: False)

    async for _pilot, screen in _mounted():
        assert str(screen.query_one("#collab-sent", Static).render()) == "Sent: 4"
        assert str(screen.query_one("#collab-received", Static).render()) == "Received: 9"


async def test_table_rows_render_from_an_interactions_batch(monkeypatch) -> None:
    """A batch from the client becomes rows with the six designed columns."""
    fake = _FakeClient(
        interactions=[
            {
                "id": 1,
                "ts": 1700000000,
                "method": "GET",
                "path": "/api/collab/oast/c/deadbeef",
                "query": "p=ssrf",
                "ip": "203.0.113.7",
                "ua": "curl/8.4.0",
            }
        ],
        last_id=1,
    )
    monkeypatch.setattr(CollabScreen, "_oast_enabled", lambda _self: True)
    monkeypatch.setattr(CollabScreen, "_licence_key", lambda _self: "lic-1")
    monkeypatch.setattr("pentool.tui.screens.collab.screen._build_client", lambda _key: fake)

    async for _pilot, screen in _mounted():
        screen.display = True
        await screen._poll()

        table = screen.query_one("#collab-table", DataTable)
        assert [str(column.label) for column in table.columns.values()] == list(COLUMNS)
        assert table.row_count == 1
        row = tuple(str(cell) for cell in table.get_row_at(0))
        assert row[1:] == (
            "GET",
            "/api/collab/oast/c/deadbeef",
            "p=ssrf",
            "203.0.113.7",
            "curl/8.4.0",
        )
        assert row[0] != "-", "the timestamp must render, not fall back to a dash"
        assert str(screen.query_one("#collab-received", Static).render()) == "Received: 1"


async def test_off_screen_shows_the_switch_and_does_not_call_the_client(monkeypatch) -> None:
    """With the checkbox off there is no client at all — and the status says why."""
    calls: list[str] = []

    def _never(_key: str):
        calls.append("built")
        raise AssertionError("a client was built while the collaborator is off")

    monkeypatch.setattr(CollabScreen, "_oast_enabled", lambda _self: False)
    monkeypatch.setattr("pentool.tui.screens.collab.screen._build_client", _never)

    async for _pilot, screen in _mounted():
        await screen._poll()
        assert calls == []
        status = str(screen.query_one("#collab-status", Static).render())
        assert "off" in status.lower()
        assert "URL: —" in str(screen.query_one("#collab-url", Static).render())


async def test_poll_timer_is_ten_seconds_and_polls(monkeypatch) -> None:
    """The screen schedules the 10-second poll the design asks for."""
    intervals: list[float] = []
    real_set_interval = CollabScreen.set_interval

    def _spy(self, interval, callback, *args, **kwargs):
        intervals.append(float(interval))
        return real_set_interval(self, interval, callback, *args, **kwargs)

    monkeypatch.setattr(CollabScreen, "set_interval", _spy)

    async for _pilot, screen in _mounted():
        assert CollabScreen.POLL_INTERVAL == 10.0
        assert 10.0 in intervals, "the 10-second poll was not scheduled"
        assert callable(screen._poll), "_poll must stay the monkeypatchable entry point"


def test_row_values_and_timestamps_are_tolerant() -> None:
    """Junk from the worker degrades to empty cells, never an exception."""
    assert row_values({}) == ("-", "", "", "", "", "")
    assert format_ts(None) == "-"
    assert format_ts("soon") == "-"
    assert format_ts(0) == "-"
    # The worker stores Date.now(): milliseconds must not render as year 55 000.
    assert format_ts(1_700_000_000_000) == format_ts(1_700_000_000)


async def test_the_module_opens_from_the_catalog_with_its_header() -> None:
    """End to end: `L`/catalog → registry → screen, and the header shows the counters."""
    from pentool.core.license import LicenseInfo, refresh_session_license
    from pentool.tui import module_catalog
    from pentool.tui.app import PentoolApp

    module = module_catalog.get("collab")
    assert module is not None, "the collab module is not in the catalog"
    assert module.hotkey == "L"
    assert module.license_feature == "scanner_pro"

    refresh_session_license(LicenseInfo(valid=True, plan="pro", features=["scanner_pro"]))
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(200, 50)) as pilot:
        for _ in range(15):
            await pilot.pause()
        app.action_switch_module("collab")
        for _ in range(30):
            await pilot.pause()

        screen = app.module_screen("collab")
        assert isinstance(screen, CollabScreen), "the Collab module did not open its screen"
        counters = str(app.query_one("#hdr-counters").render())
        assert "Sent 0" in counters and "Recv 0" in counters
        assert screen.query_one("#collab-table", DataTable).row_count == 0


class _FakeClient:
    """Stand-in for `OastClient`: records the `since` it was asked for."""

    def __init__(self, interactions: list[dict], last_id: int) -> None:
        self._payload = {"items": list(interactions), "last_id": last_id}
        self.since: list[int] = []

    def fetch_token(self) -> dict:
        return {"token": "t" * 32, "url": "https://collab.pentool.pro/api/collab/oast/c/" + "t" * 32}

    def fetch_interactions(self, since: int = 0) -> dict:
        self.since.append(since)
        return dict(self._payload)
