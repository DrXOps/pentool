"""Collab dialog: F4 opens CollabDialog; Create room turns collab online.

The network client is never constructed here — `_collab_client` is replaced with a
fake, and the PRO gate `collab_enabled` is monkeypatched per test.
"""

from __future__ import annotations

from pentool.services.collab import client as collab_client
from pentool.tui.app import PentoolApp
from pentool.tui.dialogs.collab_dialog import CollabDialog


class _FakeClient:
    def __init__(self, room_id: str = "r1") -> None:
        self.room_id = room_id
        self.create_calls = 0

    def create_room(self, name: str = "") -> dict:
        self.create_calls += 1
        return {"room_id": self.room_id}

    def fetch_events(self, room_id: str, since: int = 0, limit: int = 200) -> dict:
        return {"events": []}


async def test_action_open_collab_opens_dialog_and_create_turns_online(monkeypatch) -> None:
    fake = _FakeClient()
    monkeypatch.setattr(collab_client, "collab_enabled", lambda: True)
    monkeypatch.setattr("pentool.tui.app.CollabMixin._collab_client", lambda _self: fake)

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await app.action_open_collab()
        await pilot.pause()
        assert isinstance(app.screen, CollabDialog)

        await pilot.click("#btn-collab-create")
        await pilot.pause()
        assert not isinstance(app.screen, CollabDialog)
        assert app.collab_room_id == "r1"
        assert app.collab_state == "online"
        assert fake.create_calls == 1
