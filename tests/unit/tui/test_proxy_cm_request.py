"""Copy / send-to from Proxy history must not answer "No request" on a selected row.

The context menu built its raw request from `#req-editor → TextArea#http-body`, an id that
disappeared in the cards refactor (the body is `#cp-body-widget` now). Every lookup raised
`NoMatches`, the mixin got an empty string and told the user "No request" — with the request
plainly visible on screen.
"""

from __future__ import annotations

from pentool.tui.screens.proxy.screen import ProxyScreen, _raw_request_from_entry

ENTRY = {
    "id": 7,
    "method": "POST",
    "url": "https://api.example.com/v1/items?debug=1",
    "request_headers": {"Content-Type": "application/json", "X-Test": "1"},
    "request_body": '{"a": 1}',
}


def test_the_fallback_rebuilds_a_real_request_line() -> None:
    raw = _raw_request_from_entry(ENTRY)

    assert raw.startswith("POST /v1/items?debug=1 HTTP/1.1\r\n"), raw
    assert "Host: api.example.com" in raw
    assert "Content-Type: application/json" in raw
    assert raw.endswith('{"a": 1}')


def test_the_host_header_is_not_duplicated() -> None:
    entry = dict(ENTRY, request_headers={"host": "already.example.com"})
    raw = _raw_request_from_entry(entry)

    assert raw.count("host:") + raw.count("Host:") == 1, raw


async def test_a_selected_row_gives_text_even_when_the_panel_is_empty() -> None:
    """The panel may be empty (tab never opened); the stored entry must still be copied."""
    screen = object.__new__(ProxyScreen)
    screen._rendered_entry = ENTRY
    # `query_one` for both panels raises NoMatches, exactly as on a never-opened WS tab.
    screen.query_one = lambda *_a, **_k: (_ for _ in ()).throw(_no_matches())  # type: ignore[method-assign]

    raw = screen._cm_get_raw_request()

    assert raw.startswith("POST /v1/items"), f"контекстное меню получило пустой запрос: {raw!r}"


def _no_matches() -> Exception:
    from textual.css.query import NoMatches

    return NoMatches("not mounted")


async def test_nothing_selected_still_answers_empty() -> None:
    """No selection, no panel: an empty string is correct, and the caller says so."""
    screen = object.__new__(ProxyScreen)
    screen._rendered_entry = None
    screen.query_one = lambda *_a, **_k: (_ for _ in ()).throw(_no_matches())  # type: ignore[method-assign]

    assert screen._cm_get_raw_request() == ""
