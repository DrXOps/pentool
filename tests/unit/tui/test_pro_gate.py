"""PRO gates: visible, disabled, with a reason.

The Scanner export menu used to *remove* the PRO formats for free users, and the Intruder Smart
payloads button only explained itself after a click. Both read as "the feature does not exist";
now the control is always on screen and the tooltip says what unlocks it.
"""

from __future__ import annotations

import types

from pentool.tui.pro_gate import PRO_REQUIRED_TOOLTIP, apply_pro_gate


def _widget() -> types.SimpleNamespace:
    return types.SimpleNamespace(display=False, disabled=True, tooltip="")


def test_free_licence_keeps_the_control_visible_and_explains() -> None:
    widget = _widget()

    apply_pro_gate(widget, False, on_tooltip="HackerOne export")

    assert widget.display is True
    assert widget.disabled is True
    assert widget.tooltip == PRO_REQUIRED_TOOLTIP


def test_pro_licence_enables_the_control() -> None:
    widget = _widget()

    apply_pro_gate(widget, True, on_tooltip="HackerOne export")

    assert widget.display is True
    assert widget.disabled is False
    assert widget.tooltip == "HackerOne export"


def test_custom_off_tooltip_is_used_when_disabled() -> None:
    widget = _widget()

    apply_pro_gate(widget, False, off_tooltip="PRO required")

    assert widget.disabled is True
    assert widget.tooltip == "PRO required"
