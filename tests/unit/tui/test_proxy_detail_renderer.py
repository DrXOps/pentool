"""HTTP and WS history are painted by one detail renderer (step 6.4 of TUI unification).

The two panes had a copy each; they drifted (the WS copy never filled the inspector, the
comment was stashed at a different moment, log messages named different symptoms). The ids
are data now, the painting is one function, and the race guard stays keyed per tab.
"""

from __future__ import annotations

from pentool.tui.screens.proxy.screen import ProxyScreen


class _Recorder:
    """Stands in for HttpView / InspectorPanel: records what the renderer painted."""

    def __init__(self, selector: str, calls: list[tuple[str, str]]) -> None:
        self.selector = selector
        self._calls = calls

    def load_raw_http(self, raw: str) -> None:
        self._calls.append((self.selector, raw))

    def load(self, request, response=None) -> None:  # noqa: ANN001 - Textual widget API
        self._calls.append((self.selector, "inspector"))


def _screen() -> tuple[ProxyScreen, list[tuple[str, str]]]:
    screen = object.__new__(ProxyScreen)
    screen._selected_req_id = None
    screen._selected_ws_req_id = None
    screen._current_comment = ""
    calls: list[tuple[str, str]] = []
    screen.query_one = lambda selector, cls=None: _Recorder(selector, calls)  # type: ignore[method-assign]
    return screen, calls


def _entry(entry_id: int = 1, comment: str = "") -> dict:
    return {
        "id": entry_id,
        "method": "GET",
        "url": f"http://example.com/{entry_id}",
        "request_headers": {"Host": "example.com"},
        "request_body": "",
        "status_code": 200,
        "response_headers": {"Content-Type": "text/html"},
        "response_body": "<html>ok</html>",
        "comment": comment,
    }


def test_http_paints_its_panes_and_the_inspector() -> None:
    screen, calls = _screen()

    screen._render_entry_details(_entry(), "http")

    selectors = [selector for selector, _ in calls]
    assert "#req-editor" in selectors
    assert "#resp-viewer" in selectors
    assert "#inspector-panel" in selectors


def test_ws_paints_its_own_panes_without_an_inspector() -> None:
    screen, calls = _screen()

    screen._render_entry_details(_entry(), "ws")

    selectors = [selector for selector, _ in calls]
    assert "#ws-req-editor" in selectors
    assert "#ws-resp-viewer" in selectors
    assert "#req-editor" not in selectors, "WS-кадр не должен рисоваться в HTTP-панели"
    assert "#inspector-panel" not in selectors


def test_the_race_guard_is_keyed_to_the_tables_own_selection() -> None:
    """HTTP selection moved on, WS selection did not: the WS paint must still happen."""
    screen, calls = _screen()
    screen._selected_req_id = 2
    screen._selected_ws_req_id = 1

    screen._render_entry_details(_entry(1), "ws")

    assert calls, "WS-панель не заполнилась из-за выбора в другой таблице"


def test_a_stale_http_entry_is_dropped() -> None:
    screen, calls = _screen()
    screen._selected_req_id = 2

    screen._render_entry_details(_entry(1), "http")

    assert calls == []


def test_comment_is_stashed_for_the_comment_dialog() -> None:
    screen, _calls = _screen()

    screen._render_entry_details(_entry(1, comment="interesting"), "http")

    assert screen._current_comment == "interesting"


def test_no_response_renders_a_placeholder() -> None:
    screen, calls = _screen()
    entry = _entry()
    entry["status_code"] = None

    screen._render_entry_details(entry, "http")

    rendered = [raw for selector, raw in calls if selector == "#resp-viewer"]
    assert rendered == ["(no response)"]
