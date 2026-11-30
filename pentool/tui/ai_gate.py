"""One rule for AI-gated controls: visible, disabled, with a reason.

The owner asked to standardise this after two complaints in one week: the Scanner's "Use AI"
checkbox could be shown while AI was off, and the Intruder's Smart button disappeared entirely
when AI was off (the owner remembered it existing). A hidden control reads as a removed feature; a visible but
disabled one explains itself.

Every AI-gated widget goes through `apply_ai_gate` — no screen-local `display = ai_on` logic.
"""

from __future__ import annotations

from typing import Any

__all__ = ["AI_OFF_TOOLTIP", "apply_ai_gate"]

AI_OFF_TOOLTIP = "Requires AI — enable it in Settings → AI"


def apply_ai_gate(widget: Any, ai_on: bool, *, on_tooltip: str = "", off_tooltip: str = AI_OFF_TOOLTIP) -> None:
    """Keep an AI-gated control visible; enable it only when AI is on.

    Args:
        widget: any Textual widget with `display`, `disabled` and `tooltip`.
        ai_on: the global AI mode (`Config.ai_enabled`).
        on_tooltip: what the control does when it is available.
        off_tooltip: why it is disabled (defaults to the standard hint).
    """
    widget.display = True
    widget.disabled = not ai_on
    widget.tooltip = on_tooltip if ai_on else off_tooltip
