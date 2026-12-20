"""Collaborator wiring for the TUI: create/join a room, publish, poll, status.

Uses the existing `pentool.services.collab.client.CollabClient` (PRO feature
`team_collab`). v1 transport is HTTP polling: `fetch_events(since=last_seq)` on a
timer while a room is joined. No network calls happen unless the user joins a room.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 10.0


class CollabMixin:
    """App mixin: collaborator state and polling."""

    #: room id when joined, None otherwise
    collab_room_id: str | None = None
    #: "off" | "online" | "error"
    collab_state: str = "off"
    #: last applied event seq
    collab_last_seq: int = 0
    #: events received from other members (kept for the UI / tests)
    collab_events: list[dict[str, Any]] | None = None
    #: active poll timer when a room is joined, None otherwise
    _collab_timer: Any = None

    def _collab_client(self):  # type: ignore[no-untyped-def]
        from pentool.core.config import get_config
        from pentool.core.license import get_session_license
        from pentool.services.collab.client import CollabClient

        cfg = get_config()
        endpoint = str(getattr(cfg, "collab_endpoint", "") or "https://collab.pentool.pro")
        info = get_session_license()
        key = str(getattr(info, "license_key", "") or "") if info else ""
        machine = str(getattr(info, "machine_id", "") or "") if info else ""
        return CollabClient(licence_key=key, machine_id=machine, endpoint=endpoint)

    def _collab_require_pro(self) -> bool:
        from pentool.services.collab.client import collab_enabled

        if collab_enabled():
            return True
        self.notify(  # type: ignore[attr-defined]
            "Collaborator requires a PRO licence (team_collab)", severity="warning", timeout=6
        )
        return False

    def _collab_apply_events(self, events: list[dict[str, Any]]) -> None:
        """Keep incoming events for the rest of the app and advance last_seq."""
        if self.collab_events is None:
            self.collab_events = []
        for event in events:
            self.collab_events.append(event)
            seq = event.get("seq")
            if isinstance(seq, int) and seq > self.collab_last_seq:
                self.collab_last_seq = seq

    def _collab_set_state(self, state: str) -> None:
        from pentool.tui.mixins.safe_query import safe_query_one
        from pentool.tui.widgets.statusbar import StatusBar

        self.collab_state = state
        bar = safe_query_one(self, "#statusbar", StatusBar, context="collab: statusbar")
        if bar is not None:
            bar.collab = state

    def _collab_stop_polling(self) -> None:
        """Cancel the active poll timer, if any, so only one runs at a time."""
        timer = self._collab_timer
        if timer is not None:
            timer.stop()
        self._collab_timer = None

    async def action_open_collab(self) -> None:
        """Open the collaborator dialog: create a room or join by invite token."""
        from pentool.tui.dialogs.collab_dialog import CollabDialog

        await self.push_screen(CollabDialog(), self._on_collab_result)  # type: ignore[attr-defined]

    def _on_collab_result(self, result: tuple[str, str] | None) -> None:
        if not result:
            return
        action, token = result
        if action == "create":
            self.collab_create_room()
        elif action == "join":
            if token:
                self.collab_join(token)
            else:
                self.notify("Enter an invite token to join", severity="warning", timeout=4)  # type: ignore[attr-defined]

    def collab_create_room(self, name: str = "") -> bool:
        """Create a room for the current project; returns True on success."""
        from pentool.services.collab.client import CollabError, collab_enabled

        if not collab_enabled():
            self._collab_require_pro()
            return False
        try:
            data = self._collab_client().create_room(name)
        except CollabError as exc:
            self.notify(f"Collaborator: {exc.code}", severity="error", timeout=6)  # type: ignore[attr-defined]
            self._collab_set_state("error")
            return False
        except (OSError, ValueError) as exc:
            log.warning("collab: transport error: %s", type(exc).__name__)
            self.notify("Collaborator: connection error", severity="warning", timeout=4)  # type: ignore[attr-defined]
            self._collab_set_state("error")
            return False
        room = str(data.get("room_id") or "")
        if not room:
            self._collab_set_state("error")
            return False
        self.collab_room_id = room
        self.collab_last_seq = 0
        self.collab_events = []
        self._collab_set_state("online")
        self._collab_stop_polling()
        self._collab_timer = self.set_interval(POLL_INTERVAL_SECONDS, self.collab_poll_once)
        return True

    def collab_join(self, token: str) -> bool:
        """Join a room by invite token; returns True on success."""
        from pentool.services.collab.client import CollabError, collab_enabled

        if not collab_enabled():
            self._collab_require_pro()
            return False
        try:
            data = self._collab_client().join(token)
        except CollabError as exc:
            self.notify(f"Collaborator: {exc.code}", severity="error", timeout=6)  # type: ignore[attr-defined]
            self._collab_set_state("error")
            return False
        except (OSError, ValueError) as exc:
            log.warning("collab: transport error: %s", type(exc).__name__)
            self.notify("Collaborator: connection error", severity="warning", timeout=4)  # type: ignore[attr-defined]
            self._collab_set_state("error")
            return False
        room = str(data.get("room_id") or "")
        if not room:
            self._collab_set_state("error")
            return False
        self.collab_room_id = room
        self.collab_last_seq = 0
        self.collab_events = []
        self._collab_set_state("online")
        self._collab_stop_polling()
        self._collab_timer = self.set_interval(POLL_INTERVAL_SECONDS, self.collab_poll_once)
        return True

    def collab_publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Publish one event when a room is joined; failures are shown, never raised."""
        if not self.collab_room_id:
            return
        from pentool.services.collab.client import CollabError

        try:
            self._collab_client().post_event(self.collab_room_id, event_type, payload)
        except CollabError as exc:
            log.warning("collab: publish failed: HTTP %s %s", exc.status, exc.code)
            self.notify(f"Collaborator: {exc.code}", severity="warning", timeout=4)  # type: ignore[attr-defined]
        except (OSError, ValueError) as exc:
            log.warning("collab: transport error: %s", type(exc).__name__)
            self.notify("Collaborator: connection error", severity="warning", timeout=4)  # type: ignore[attr-defined]

    def collab_poll_once(self) -> None:
        """Fetch events since last_seq and apply them; never raises."""
        if not self.collab_room_id:
            return
        from pentool.services.collab.client import CollabError

        try:
            data = self._collab_client().fetch_events(self.collab_room_id, since=self.collab_last_seq)
        except CollabError as exc:
            log.warning("collab: poll failed: HTTP %s %s", exc.status, exc.code)
            self._collab_set_state("error")
            return
        except (OSError, ValueError) as exc:
            log.warning("collab: transport error: %s", type(exc).__name__)
            self.notify("Collaborator: connection error", severity="warning", timeout=4)  # type: ignore[attr-defined]
            self._collab_set_state("error")
            return
        data = data if isinstance(data, dict) else {}
        events = data.get("events")
        if isinstance(events, list) and events:
            try:
                self._collab_apply_events([e for e in events if isinstance(e, dict)])
            except (KeyError, TypeError, ValueError):
                log.warning("collab: bad event payload")
        self._collab_set_state("online")
