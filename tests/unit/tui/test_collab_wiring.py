"""Collab wiring: CollabMixin is mixed into PentoolApp and drives the status bar.

The network client is never constructed here — `_collab_client` is replaced with a
fake, and the PRO gate `collab_enabled` is monkeypatched per test.
"""

from __future__ import annotations

from pentool.services.collab import client as collab_client
from pentool.tui.app import PentoolApp
from pentool.tui.widgets.statusbar import StatusBar


class _FakeClient:
    def __init__(self, room_id: str = "r1", events: list[dict] | None = None) -> None:
        self.room_id = room_id
        self.events: list[dict] = events or []
        self.create_calls = 0
        self.fetch_calls = 0

    def create_room(self, name: str = "") -> dict:
        self.create_calls += 1
        return {"room_id": self.room_id}

    def fetch_events(self, room_id: str, since: int = 0, limit: int = 200) -> dict:
        self.fetch_calls += 1
        return {"events": list(self.events)}


async def test_app_boots_with_the_statusbar_collab_slot_off() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app.query_one("#statusbar", StatusBar).collab == "off"
        app.query_one("#collab-status")


async def test_create_room_turns_collab_online_and_poll_applies_events(monkeypatch) -> None:
    fake = _FakeClient(events=[{"seq": 1, "type": "presence", "payload": {"state": "join"}}])
    monkeypatch.setattr(collab_client, "collab_enabled", lambda: True)
    monkeypatch.setattr("pentool.tui.app.CollabMixin._collab_client", lambda _self: fake)

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app.collab_create_room() is True
        await pilot.pause()
        assert app.collab_state == "online"
        assert app.collab_room_id == "r1"
        assert app.query_one("#statusbar", StatusBar).collab == "online"
        assert fake.create_calls == 1

        app.collab_poll_once()
        await pilot.pause()
        assert app.collab_last_seq == 1
        assert app.collab_events is not None and len(app.collab_events) == 1
        assert fake.fetch_calls == 1


async def test_free_licence_never_calls_the_client(monkeypatch) -> None:
    fake = _FakeClient()
    monkeypatch.setattr(collab_client, "collab_enabled", lambda: False)
    monkeypatch.setattr("pentool.tui.app.CollabMixin._collab_client", lambda _self: fake)

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app.collab_create_room() is False
        assert app.collab_state == "off"
        assert fake.create_calls == 0
