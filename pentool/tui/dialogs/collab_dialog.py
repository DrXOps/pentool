"""Collaborator dialog — create a room or join one by invite token."""

from __future__ import annotations

from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, Label

from pentool.core.logging import get_logger
from pentool.tui.dialogs.base_dialog import BaseDialog
from pentool.tui.widgets.toolbar_button import ToolbarButton

logger = get_logger(__name__)

_CSS = (Path(__file__).parent / "collab_dialog.tcss").read_text(encoding="utf-8")


class CollabDialog(BaseDialog):
    """Two actions: create a room, or join one with an invite token."""

    DEFAULT_CSS = _CSS

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("Collaborator (PRO)", id="prompt-label")
            yield Label("Invite token to join (leave empty to create a room):", id="collab-prompt")
            yield Input(id="collab-token", placeholder="invite token...", compact=True)
            with Horizontal(id="buttons"):
                yield ToolbarButton("Create room", "btn-collab-create")
                yield ToolbarButton("Join", "btn-collab-join")
                yield ToolbarButton("Close", "btn-collab-close")

    def on_mount(self) -> None:
        self.query_one("#collab-token", Input).focus()

    def _token(self) -> str:
        return self.query_one("#collab-token", Input).value.strip()

    @on(ToolbarButton.Pressed, "#btn-collab-create")
    def _create(self, _: ToolbarButton.Pressed) -> None:
        self.dismiss(("create", ""))

    @on(ToolbarButton.Pressed, "#btn-collab-join")
    def _join(self, _: ToolbarButton.Pressed) -> None:
        self.dismiss(("join", self._token()))

    @on(ToolbarButton.Pressed, "#btn-collab-close")
    def _close(self, _: ToolbarButton.Pressed) -> None:
        self.action_cancel()

    def on_key(self, event) -> None:
        if event.key == "escape":
            self.action_cancel()
        elif event.key == "enter":
            self._join(None)
