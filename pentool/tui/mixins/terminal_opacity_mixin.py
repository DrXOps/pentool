"""Terminal WINDOW opacity: hotkey action + config-driven autostart.

Part of the window-opacity feature (design: `develop/design/window-opacity.md`).
`terminal_opacity` is the transparency of the terminal emulator window; `ui_opacity`
is unrelated (an in-app colour blend) and must not be touched here.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

#: Opacity values the cycle hotkey steps through (1.0 = opaque).
CYCLE = (1.0, 0.9, 0.8, 0.7)


class TerminalOpacityMixin:
    """App mixin: F3 cycles the terminal window opacity; applied at startup."""

    def action_cycle_terminal_opacity(self) -> None:  # type: ignore[attr-defined]
        """F3: step the terminal window opacity and remember the new value."""
        from pentool.core.config import get_config
        from pentool.utils import terminal_opacity

        cfg = get_config()
        current = float(getattr(cfg, "terminal_opacity", 1.0))
        nxt = self._next_opacity(current)
        result = terminal_opacity.set_window_opacity(nxt)
        if result.applied:
            try:
                cfg.update(terminal_opacity=nxt)
            except (OSError, ValueError):
                log.exception("terminal_opacity: config write failed")
            self.notify(  # type: ignore[attr-defined]
                f"Window transparency {int(nxt * 100)}%", severity="information"
            )
            return
        # Unsupported or not enabled: say why, once per key press.
        message = result.message or "This terminal cannot change window opacity at runtime."
        self.notify(message, severity="warning", timeout=6)  # type: ignore[attr-defined]

    @staticmethod
    def _next_opacity(current: float) -> float:
        """Next value in the cycle; wraps back to opaque."""
        for index, value in enumerate(CYCLE):
            if abs(value - current) < 0.001:
                return CYCLE[(index + 1) % len(CYCLE)]
        return CYCLE[1] if current >= 0.999 else CYCLE[0]

    def apply_terminal_opacity_on_start(self) -> None:
        """Apply the saved terminal_opacity at startup; log the outcome."""
        from pentool.core.config import get_config
        from pentool.utils import terminal_opacity

        cfg = get_config()
        value = float(getattr(cfg, "terminal_opacity", 1.0))
        autostart = bool(getattr(cfg, "terminal_opacity_autostart", True))
        result = terminal_opacity.apply_on_start(value, autostart)
        if result.applied:
            log.info("terminal_opacity: applied on %s", result.terminal)
            return
        if result.status in ("unsupported", "not_enabled"):
            log.info("terminal_opacity: %s — %s", result.terminal, result.message)
        elif result.status == "error":
            log.warning("terminal_opacity: failed on %s — %s", result.terminal, result.message)
