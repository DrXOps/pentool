"""One rule for licence-gated controls: visible, disabled, with a reason.

Same story as the AI gates: a control that disappears with a free licence reads as a removed
feature, and the user never learns it can be bought or activated. PRO-only controls stay on
screen, disabled, with a tooltip that names the licence and where to activate it.

`apply_gates` covers the common case of a control that needs **both** AI and PRO (the Intruder
Smart button): every reason that currently blocks it is listed in the tooltip.
"""

from __future__ import annotations

from typing import Any

from pentool.tui.ai_gate import AI_OFF_TOOLTIP

__all__ = ["PRO_REQUIRED_TOOLTIP", "apply_gates", "apply_pro_gate"]

PRO_REQUIRED_TOOLTIP = "Available in PRO — open Settings → License to activate"


def apply_pro_gate(
    widget: Any,
    pro_on: bool,
    *,
    on_tooltip: str = "",
    off_tooltip: str = PRO_REQUIRED_TOOLTIP,
) -> None:
    """Keep a PRO-gated control visible; enable it only with the licence feature."""
    widget.display = True
    widget.disabled = not pro_on
    widget.tooltip = on_tooltip if pro_on else off_tooltip


def apply_gates(
    widget: Any,
    *,
    ai_on: bool | None = None,
    pro_on: bool | None = None,
    on_tooltip: str = "",
    ai_off_tooltip: str = AI_OFF_TOOLTIP,
    pro_off_tooltip: str = PRO_REQUIRED_TOOLTIP,
) -> None:
    """Apply every gate a control has (AI, PRO or both).

    Args:
        ai_on: `None` — the control does not depend on AI mode.
        pro_on: `None` — the control does not depend on the licence.
    """
    reasons: list[str] = []
    if ai_on is False:
        reasons.append(ai_off_tooltip)
    if pro_on is False:
        reasons.append(pro_off_tooltip)
    widget.display = True
    widget.disabled = bool(reasons)
    widget.tooltip = on_tooltip if not reasons else " · ".join(reasons)
