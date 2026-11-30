"""PRO gates: visible, disabled, with a reason — same rule as the AI gates.

The Scanner export menu used to *remove* the PRO formats for free users, and the Intruder Smart
button only explained itself after a click. Both read as "the feature does not exist"; now the
control is always on screen and the tooltip says what unlocks it.
"""

from __future__ import annotations

import types

from pentool.tui.ai_gate import AI_OFF_TOOLTIP
from pentool.tui.pro_gate import PRO_REQUIRED_TOOLTIP, apply_gates, apply_pro_gate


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


def test_combined_gates_list_every_blocking_reason() -> None:
    widget = _widget()

    apply_gates(widget, ai_on=False, pro_on=False, on_tooltip="Smart payloads")

    assert widget.disabled is True
    assert AI_OFF_TOOLTIP in widget.tooltip
    assert PRO_REQUIRED_TOOLTIP in widget.tooltip


def test_only_the_missing_licence_is_named_when_ai_is_on() -> None:
    widget = _widget()

    apply_gates(widget, ai_on=True, pro_on=False, on_tooltip="Smart payloads")

    assert widget.disabled is True
    assert widget.tooltip == PRO_REQUIRED_TOOLTIP


def test_both_gates_open_enables_the_control() -> None:
    widget = _widget()

    apply_gates(widget, ai_on=True, pro_on=True, on_tooltip="Smart payloads")

    assert widget.display is True
    assert widget.disabled is False
    assert widget.tooltip == "Smart payloads"


def test_a_gate_left_as_none_does_not_block() -> None:
    widget = _widget()

    apply_gates(widget, pro_on=True, on_tooltip="Plain control")

    assert widget.disabled is False
