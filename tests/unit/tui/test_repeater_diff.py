"""Ctrl+D diff in the Repeater: request AND response sections.

BUG-34: the panel only compared the request. The owner wants both sides visible, so
`DiffPanel.show_sections` renders a request section and a response section (the answer
of the previous send vs. the current one) in one panel — no Req/Resp toggle to find.
"""

from __future__ import annotations

from pentool.tui.screens.repeater.screen import RepeaterScreen, _TabState


class _Panel:
    def __init__(self, visible: bool = True) -> None:
        self.classes = "-visible" if visible else ""
        self.sections: list[list[tuple[str, str | None, str]]] = []
        self.cleared = 0

    def show_sections(self, sections) -> None:  # noqa: ANN001
        self.sections.append(list(sections))

    def clear(self) -> None:
        self.cleared += 1


def _screen_with_panel(panel: _Panel, state: _TabState, monkeypatch) -> RepeaterScreen:  # noqa: ANN001
    screen = object.__new__(RepeaterScreen)
    monkeypatch.setattr(RepeaterScreen, "_active_tab_id", property(lambda _self: state.tab_id))
    monkeypatch.setattr(RepeaterScreen, "_diff_panel", property(lambda _self: panel))
    monkeypatch.setattr(screen, "_get_tab_state", lambda _tab_id: state, raising=False)
    monkeypatch.setattr(screen, "_current_request_text", lambda _tab_id: "GET /edited HTTP/1.1", raising=False)
    monkeypatch.setattr(screen, "_current_response_text", lambda _tab_id: "HTTP/1.1 500 Oops", raising=False)
    monkeypatch.setattr(screen, "notify_user", lambda *_a, **_k: None, raising=False)
    return screen


def test_both_sides_are_rendered_at_once(monkeypatch) -> None:  # noqa: ANN001
    state = _TabState("tab-1", "Tab")
    state.last_sent_text = "GET /sent HTTP/1.1"
    state.last_response_text = "HTTP/1.1 200 OK"
    panel = _Panel()
    screen = _screen_with_panel(panel, state, monkeypatch)

    screen._refresh_diff_panel_if_visible()

    assert panel.sections == [
        [
            ("request", "GET /sent HTTP/1.1", "GET /edited HTTP/1.1"),
            ("response", "HTTP/1.1 200 OK", "HTTP/1.1 500 Oops"),
        ]
    ]


def test_response_without_a_baseline_gets_a_hint_section(monkeypatch) -> None:  # noqa: ANN001
    state = _TabState("tab-1", "Tab")
    state.last_sent_text = "GET /sent HTTP/1.1"
    state.response_text = "HTTP/1.1 200 OK"
    panel = _Panel()
    screen = _screen_with_panel(panel, state, monkeypatch)

    screen._refresh_diff_panel_if_visible()

    sections = panel.sections[0]
    assert sections[0] == ("request", "GET /sent HTTP/1.1", "GET /edited HTTP/1.1")
    assert sections[1][0] == "response"
    assert sections[1][1] is None, "no previous answer yet — the panel prints a hint, not the body"


def test_hidden_panel_is_not_touched(monkeypatch) -> None:  # noqa: ANN001
    state = _TabState("tab-1", "Tab")
    state.last_sent_text = "GET /sent HTTP/1.1"
    panel = _Panel(visible=False)
    screen = _screen_with_panel(panel, state, monkeypatch)

    screen._refresh_diff_panel_if_visible()

    assert panel.sections == []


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
