"""One rule for AI-gated controls: visible, disabled when AI is off, with a reason.

The owner asked to standardise this after the Scanner checkbox could appear while AI was off and
the Intruder Smart button disappeared entirely. A hidden control reads as a
removed feature; a visible, disabled one explains itself. Every screen now goes through
`apply_ai_gate`, so the behaviour cannot drift again.
"""

from __future__ import annotations

import types

from pentool.tui.ai_gate import AI_OFF_TOOLTIP, apply_ai_gate


def _widget() -> types.SimpleNamespace:
    return types.SimpleNamespace(display=False, disabled=True, tooltip="")


def test_ai_off_keeps_the_control_visible_and_explains_why() -> None:
    widget = _widget()

    apply_ai_gate(widget, False, on_tooltip="Generate payloads with AI")

    assert widget.display is True, "the control must stay visible: a hidden one reads as a removed feature"
    assert widget.disabled is True
    assert widget.tooltip == AI_OFF_TOOLTIP


def test_ai_on_enables_the_control_with_its_own_hint() -> None:
    widget = _widget()

    apply_ai_gate(widget, True, on_tooltip="Generate payloads with AI")

    assert widget.display is True
    assert widget.disabled is False
    assert widget.tooltip == "Generate payloads with AI"


def test_the_reason_can_be_overridden() -> None:
    widget = _widget()

    apply_ai_gate(widget, False, off_tooltip="AI is off: Settings → AI")

    assert widget.tooltip == "AI is off: Settings → AI"
