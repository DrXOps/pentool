"""AppMixin — common helpers for TUI screens that access the app level."""

from __future__ import annotations

import asyncio

from pentool.core.error_guard import err as _err
from pentool.core.logging import get_logger

logger = get_logger(__name__)


class AppMixin:
    """Mixin with helpers for app-level access and cross-module sends."""

    def err(self, exception: Exception, context: str = "", severity: str = "error") -> None:
        """Log exception + TUI notify — shorthand for error_guard.err."""
        _err(exception, context, self, severity=severity)

    def refresh_header(self) -> None:
        """Ask the app to redraw the module header.

        Screens call this after state changes that alter header buttons (start/stop,
        capture, tab add/remove). A screen can exist without an app in unit tests, so
        the lookup is guarded — the same three lines were copy-pasted in six screens.
        """
        refresh = getattr(getattr(self, "app", None), "refresh_header", None)
        if callable(refresh):
            refresh()

    def _get_proxy(self):
        try:
            return self.app.get_proxy_api().proxy  # type: ignore[attr-defined]
        except Exception:
            return None

    def _get_proxy_api(self):
        try:
            return self.app.get_proxy_api()  # type: ignore[attr-defined]
        except Exception:
            return None

    def _get_db_path(self) -> str:
        try:
            return self.app.db_path  # type: ignore[attr-defined]
        except Exception:
            return ""

    async def _utils_tool(self, kind: str) -> object | None:
        """Get-or-mount the Utils module and return the tool mounted in *kind*.

        Decoder, Comparer and Sequencer are **sub-tabs of the Utils module** since the
        three standalone tools moved into one module (`utils/screen.py`, `UTILS_TABS`).
        Asking for a module called ``decoder``/``comparer`` found no screen at all, so
        the Repeater's «→ Decoder»/«→ Comparer» buttons did nothing (BUG-32).

        The sub-tab body is built on demand, so the tool may not exist in the same
        frame the sub-tab was selected: wait a few frames for it.
        """
        from pentool.tui.screens.utils.screen import UtilsScreen

        utils = await self.app.ensure_module_screen("utils", UtilsScreen)  # type: ignore[attr-defined]
        if utils is None:
            return None
        utils.select_subtab(kind)
        for _ in range(25):
            tool = utils._active_tool()
            if tool is not None:
                return tool
            await asyncio.sleep(0.02)
        return None

    @staticmethod
    def _comparer_side(tool: object) -> str:
        """``"left"`` when the left pane is empty, else ``"right"``."""
        left_text = ""
        try:
            panel = tool.query_one("#cmp-left-panel")  # type: ignore[attr-defined]
            content = getattr(panel, "content_widget", None)
            left_text = getattr(content, "text", "") or ""
        except Exception:  # noqa: BLE001 — an unreadable pane means "treat as empty"
            logger.debug("comparer: left pane not readable, using the left side", exc_info=True)
            left_text = ""
        return "right" if left_text.strip() else "left"

    async def _send_to_decoder(self, text: str) -> None:
        """Open Utils → Decoder and drop *text* into it.

        Async because the target module may not be mounted at all (lazy screens):
        `ensure_module_screen` mounts it on demand, which is exactly the case "send to
        Decoder from the Proxy context menu without ever opening Decoder".
        """
        try:
            if not text or not text.strip():
                self.notify_user("No text to send", severity="warning")  # type: ignore[attr-defined]
                return
            tool = await self._utils_tool("decoder")
            load = getattr(tool, "load_text", None) if tool is not None else None
            if not callable(load):
                self.notify_user("Decoder is unavailable", severity="error")  # type: ignore[attr-defined]
                return
            load(text)
            self.app.action_switch_module("utils")  # type: ignore[attr-defined]
            self.notify_user("Sent to Decoder", timeout=2)  # type: ignore[attr-defined]
        except Exception as exc:
            self.err(exc, "Could not send to Decoder")

    async def _send_to_comparer(self, text: str, label: str = "") -> None:
        """Open Utils → Comparer and load *text* on the free side."""
        try:
            if not text or not text.strip():
                self.notify_user("No text to send", severity="warning")  # type: ignore[attr-defined]
                return
            tool = await self._utils_tool("comparer")
            if tool is None:
                self.notify_user("Comparer is unavailable", severity="error")  # type: ignore[attr-defined]
                return
            side = self._comparer_side(tool)
            load = getattr(tool, f"load_{side}", None)
            if not callable(load):
                self.notify_user("Comparer is unavailable", severity="error")  # type: ignore[attr-defined]
                return
            load(text, label=label or "Request")
            self.app.action_switch_module("utils")  # type: ignore[attr-defined]
            self.notify_user(f"Sent to Comparer ({side})", timeout=2)  # type: ignore[attr-defined]
        except Exception as exc:
            self.err(exc, "Could not send to Comparer")
