"""Ctrl+D diff in the Repeater: the response side is compared too.

BUG-34: `DiffPanel.show_diff(last_sent_text, current_text)` only ever compared the
request; `_TabState.response_text` was never filled, and the panel had no Req/Resp
switch. Now the previous answer is kept as the baseline and the panel can show
either side.
"""

from __future__ import annotations

from pentool.tui.screens.repeater.screen import RepeaterScreen, _TabState
from pentool.tui.widgets.diff_panel import DiffPanel


class _Panel:
    def __init__(self, target: str = "request", visible: bool = True) -> None:
        self.target = target
        self.classes = "-visible" if visible else ""
        self.diffs: list[tuple[str, str, str | None]] = []
        self.notes: list[str] = []

    def show_diff(self, old_text: str, new_text: str, *, target: str | None = None) -> None:
        self.diffs.append((old_text, new_text, target))

    def show_note(self, note: str) -> None:
        self.notes.append(note)

    def clear(self) -> None:
        self.diffs.clear()


def _screen_with_panel(panel: _Panel, state: _TabState, monkeypatch) -> RepeaterScreen:  # noqa: ANN001
    screen = object.__new__(RepeaterScreen)
    monkeypatch.setattr(RepeaterScreen, "_active_tab_id", property(lambda _self: state.tab_id))
    monkeypatch.setattr(RepeaterScreen, "_diff_panel", property(lambda _self: panel))
    monkeypatch.setattr(screen, "_get_tab_state", lambda _tab_id: state, raising=False)
    monkeypatch.setattr(screen, "_current_request_text", lambda _tab_id: "GET /edited HTTP/1.1", raising=False)
    monkeypatch.setattr(screen, "_current_response_text", lambda _tab_id: "HTTP/1.1 500 Oops", raising=False)
    monkeypatch.setattr(screen, "notify_user", lambda *_a, **_k: None, raising=False)
    return screen


def test_request_side_diff_is_unchanged(monkeypatch) -> None:  # noqa: ANN001
    state = _TabState("tab-1", "Tab")
    state.last_sent_text = "GET /sent HTTP/1.1"
    panel = _Panel(target="request")
    screen = _screen_with_panel(panel, state, monkeypatch)

    screen._refresh_diff_panel_if_visible()

    assert panel.diffs == [("GET /sent HTTP/1.1", "GET /edited HTTP/1.1", "request")]


def test_response_side_diff_uses_the_previous_answer(monkeypatch) -> None:  # noqa: ANN001
    state = _TabState("tab-1", "Tab")
    state.last_response_text = "HTTP/1.1 200 OK"
    state.response_text = "HTTP/1.1 500 Oops"
    panel = _Panel(target="response")
    screen = _screen_with_panel(panel, state, monkeypatch)

    screen._refresh_diff_panel_if_visible()

    assert panel.diffs == [("HTTP/1.1 200 OK", "HTTP/1.1 500 Oops", "response")]


def test_response_side_without_a_baseline_explains_instead_of_an_empty_diff(monkeypatch) -> None:  # noqa: ANN001
    state = _TabState("tab-1", "Tab")
    state.response_text = "HTTP/1.1 200 OK"
    panel = _Panel(target="response")
    screen = _screen_with_panel(panel, state, monkeypatch)

    screen._refresh_diff_panel_if_visible()

    assert panel.diffs == []
    assert panel.notes and "no previous response" in panel.notes[0].lower()


def test_send_moves_the_old_answer_to_the_baseline() -> None:
    state = _TabState("tab-1", "Tab")
    state.response_text = "HTTP/1.1 200 first"

    RepeaterScreen._record_response_snapshot(state, "HTTP/1.1 200 second")
    assert state.response_text == "HTTP/1.1 200 second"
    assert state.last_response_text == "HTTP/1.1 200 first"

    # A second send compares against the previous answer, not against the first one.
    RepeaterScreen._record_response_snapshot(state, "HTTP/1.1 403 third")
    assert state.last_response_text == "HTTP/1.1 200 second"
    assert state.response_text == "HTTP/1.1 403 third"


def test_diff_panel_switches_between_request_and_response(monkeypatch) -> None:  # noqa: ANN001
    panel = object.__new__(DiffPanel)
    panel._target = "request"
    posted: list[object] = []
    labels: list[str] = []
    monkeypatch.setattr(DiffPanel, "post_message", lambda _self, msg: posted.append(msg), raising=False)
    monkeypatch.setattr(DiffPanel, "_apply_target_label", lambda _self: labels.append(_self._target), raising=False)

    assert panel.toggle_target() == "response"
    assert panel.target == "response"
    assert isinstance(posted[-1], DiffPanel.TargetChanged)

    assert panel.toggle_target() == "request"
    assert panel.target == "request"
    assert labels == ["response", "request"]
