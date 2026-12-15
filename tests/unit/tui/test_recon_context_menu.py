"""Recon tables: rows can be sent to Repeater / Intruder / Scanner.

Owner report (2026-12-15): "from the subdomains and endpoints tables there are
no active buttons - send to Repeater or Intruder or Scanner; think of a context
menu". The menu is opened by right-click (Ctrl+click), by `m`, and by Enter on a
selected row.
"""

from __future__ import annotations

import types
from pathlib import Path

import pytest

PRO_SCREEN = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "recon" / "screen.py"
pytestmark = pytest.mark.skipif(not PRO_SCREEN.is_file(), reason="PRO tree not checked out")

if PRO_SCREEN.is_file():
    from pentool.tui.screens.recon.screen import ReconScreen, ReconTableContextMenuRequest


class _RecordingApp:
    """Captures `show_context_menu` calls and the sends that follow them."""

    def __init__(self) -> None:
        self.menus: list[tuple[list[tuple[str, str]], int, int, object]] = []
        self.notified: list[str] = []
        self.copied: list[str] = []
        self.switched: list[str] = []
        self.mounted: list[object] = []
        self.posted: list[object] = []
        self.visit_calls: list[tuple[str, str]] = []

    def show_context_menu(self, items, x, y, callback=None):  # noqa: ANN001, ANN202
        self.menus.append((list(items), x, y, callback))

    def mount(self, widget):  # noqa: ANN001, ANN202
        self.mounted.append(widget)

    def notify(self, message, **kwargs):  # noqa: ANN001, ANN202
        self.notified.append(message)

    def copy_to_clipboard(self, text):  # noqa: ANN001, ANN202
        self.copied.append(text)

    def action_switch_module(self, module_id):  # noqa: ANN001, ANN202
        self.switched.append(module_id)

    def post_message(self, message):  # noqa: ANN001, ANN202
        self.posted.append(message)

    def visit_url_for_repeater(self, url, method="GET"):  # noqa: ANN001, ANN202
        self.visit_calls.append((url, method))

    async def ensure_module_screen(self, module_id, expect=None):  # noqa: ANN001, ANN202
        return None


def _screen(monkeypatch) -> tuple[ReconScreen, _RecordingApp]:  # noqa: ANN001
    screen = object.__new__(ReconScreen)
    app = _RecordingApp()
    screen._subdomain_rows = [
        types.SimpleNamespace(host="api.example.com", ip="1.2.3.4", cdn="", alive=True, in_scope=False, found_by="dns")
    ]
    screen._endpoint_rows = [
        types.SimpleNamespace(
            path="/admin", method="POST", status=200, content_length=10, content_type="html", host="api.example.com"
        )
    ]
    screen._fuzz_results = ["https://api.example.com/search?q=1"]
    screen._cm_subdomain_host = ""
    screen._cm_subdomain_url = ""
    screen._cm_endpoint_url = ""
    screen._cm_endpoint_method = ""
    screen._cm_fuzz_url = ""
    monkeypatch.setattr(type(screen), "app", property(lambda _self: app), raising=False)
    monkeypatch.setattr(type(screen), "is_mounted", property(lambda _self: True), raising=False)
    screen._closed = True
    screen._closing = True
    return screen, app


def _labels(app: _RecordingApp) -> list[str]:
    return [label for _action, label in app.menus[-1][0]]


@pytest.fixture
def fake(monkeypatch):  # noqa: ANN001, ANN201
    return _screen(monkeypatch)


def test_endpoint_menu_offers_repeater_intruder_and_scanner(fake) -> None:  # noqa: ANN001
    screen, app = fake
    screen._open_row_menu("recon-endpoints-table", 0, 7, 9)

    assert app.menus, "no context menu was opened for the endpoint row"
    labels = " | ".join(_labels(app))
    for expected in ("Repeater", "Intruder", "Scan endpoint", "Copy URL"):
        assert expected in labels, f"{expected} missing from the endpoint menu: {labels}"
    assert app.menus[-1][1:3] == (7, 9), "the menu must open at the click position"


def test_subdomain_menu_offers_the_three_sends(fake) -> None:  # noqa: ANN001
    screen, app = fake
    screen._open_row_menu("recon-subdomains-table", 0, 3, 4)

    labels = " | ".join(_labels(app))
    for expected in ("Repeater", "Intruder", "Scan", "Scope", "Copy host"):
        assert expected in labels, f"{expected} missing from the subdomain menu: {labels}"


def test_menu_action_hands_the_row_to_the_browser_visit(fake) -> None:  # noqa: ANN001
    import asyncio

    screen, app = fake
    # The menu stores the URL; the callback reads it.
    screen._open_row_menu("recon-endpoints-table", 0, 1, 1)
    asyncio.run(screen._cm_callback("repeater", "endpoint", None))

    assert app.visit_calls == [("https://api.example.com/admin", "POST")], (
        f"endpoint was not handed to the in-project browser visit: {app.visit_calls}"
    )


def test_repeater_fallback_sends_a_real_raw_request(fake) -> None:  # noqa: ANN001
    """Without the App capture path the row must still open a non-empty request.

    The old code called `add_tab_from_request`, which Repeater never had, so the
    module opened an empty tab ("an empty request arrives in Repeater").
    """
    import asyncio

    from pentool.tui.messages import SendToRepeater

    screen, app = fake
    app.visit_url_for_repeater = None  # simulate a host without the capture path
    screen._open_row_menu("recon-subdomains-table", 0, 1, 1)
    asyncio.run(screen._cm_callback("repeater", "subdomain", None))

    assert len(app.posted) == 1, f"no request was posted to Repeater: {app.posted}"
    message = app.posted[0]
    assert isinstance(message, SendToRepeater)
    assert message.raw.startswith("GET / HTTP/1.1"), f"empty/broken request: {message.raw!r}"
    assert "Host: api.example.com" in message.raw
    assert "\r\n\r\n" in message.raw


def test_intruder_receives_a_raw_request_string(fake) -> None:  # noqa: ANN001
    """Intruder expects raw HTTP text, not a `ParsedRequest` object.

    Handing it an object loaded nothing: `load_request(raw: str)` stored it as
    pending text and the tab opened empty.
    """
    import asyncio

    from pentool.tui.messages import SendToIntruder

    screen, app = fake
    screen._open_row_menu("recon-endpoints-table", 0, 1, 1)
    asyncio.run(screen._cm_callback("intruder", "endpoint", None))

    assert len(app.posted) == 1, f"no request was posted to Intruder: {app.posted}"
    message = app.posted[0]
    assert isinstance(message, SendToIntruder)
    assert message.raw.startswith("GET /admin HTTP/1.1")
    assert "Host: api.example.com" in message.raw


def test_copy_action_puts_the_url_on_the_clipboard(fake) -> None:  # noqa: ANN001
    import asyncio

    screen, app = fake
    screen._open_row_menu("recon-endpoints-table", 0, 1, 1)
    asyncio.run(screen._cm_callback("copy", "endpoint", None))
    assert app.copied == ["https://api.example.com/admin"]


def test_the_table_posts_the_menu_request_on_right_click(monkeypatch) -> None:  # noqa: ANN001
    """`_ReconTable` turns a right-click into a message the screen handles."""
    import asyncio
    from unittest.mock import MagicMock

    from pentool.tui.screens.recon.screen import _ReconTable

    from pentool.tui.widgets.data_table import ArrowBackendDataTable

    async def _noop(_self, _event):  # noqa: ANN001
        return None

    monkeypatch.setattr(ArrowBackendDataTable, "on_event", _noop)

    table = object.__new__(_ReconTable)
    table.posted = []
    table._id = "recon-endpoints-table"
    table.post_message = lambda message: table.posted.append(message)  # type: ignore[method-assign]

    from textual.events import MouseDown

    event = MagicMock(spec=MouseDown)
    event.button = 3
    event.ctrl = False
    event.shift = False
    event.meta = False
    event.screen_x = 11
    event.screen_y = 22
    event.style = MagicMock(meta={"row": 0, "column": 1})

    asyncio.run(table.on_event(event))

    assert table.posted, "right-click produced no menu request"
    request = table.posted[0]
    assert isinstance(request, ReconTableContextMenuRequest)
    assert (request.table_id, request.row_index) == ("recon-endpoints-table", 0)
    assert (request.screen_x, request.screen_y) == (11, 22)


def test_the_screen_handles_the_table_message(fake) -> None:  # noqa: ANN001
    screen, app = fake
    request = ReconTableContextMenuRequest("recon-endpoints-table", 0, 5, 6)
    screen.on_recon_table_context_menu_request(request)
    assert app.menus, "the screen did not open the menu for the table request"


def test_m_opens_the_menu_for_the_focused_table_row(fake, monkeypatch) -> None:  # noqa: ANN001
    import types as _types

    screen, app = fake
    table = _types.SimpleNamespace(
        id="recon-subdomains-table",
        cursor_row=0,
        region=_types.SimpleNamespace(x=1, y=2),
    )
    monkeypatch.setattr(screen.app, "focused", table, raising=False)
    screen.action_context_menu()

    assert app.menus, "`m` opened no menu for the selected row"
    assert "Repeater" in " ".join(_labels(app))
