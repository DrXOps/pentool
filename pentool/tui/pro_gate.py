"""One rule for licence-gated controls: visible, disabled, with a reason.

A control that disappears with a free licence reads as a removed feature, and the
user never learns it can be bought or activated. PRO-only controls stay on screen,
disabled, with a tooltip that names the licence and where to activate it.
"""

from __future__ import annotations

from typing import Any

__all__ = ["PRO_REQUIRED_TOOLTIP", "apply_pro_gate"]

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
