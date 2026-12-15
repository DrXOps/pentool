"""Recon row → the current project's browser visit → Target + Repeater.

Owner report (2026-12-16): picking a subdomain row and sending it to Repeater
opened an empty request. The row now goes through the same capture path as
`pentool --url` (proxy + built-in browser + HTTP fallback) inside the already
open project: the host is in Target, the real request lands in HTTP History and
Repeater. These tests pin the hand-off without a browser or a live proxy.
"""

from __future__ import annotations

import types

import pytest

from pentool.tui.app import PentoolApp
from pentool.utils.parser import ParsedRequest


class _FakeProxyService:
    """History that answers with one stored exchange for the target URL."""

    def __init__(self, rows, entry=None) -> None:  # noqa: ANN001
        self._rows = list(rows)
        self._entry = entry

    async def get_history(self, offset=0, limit=100, filters=None, order_by=None, desc=True):  # noqa: ANN001, ANN202
        return list(self._rows)

    async def get_full_entry(self, row_id: int):  # noqa: ANN202
        return self._entry


def _bare_app() -> PentoolApp:
    return PentoolApp.__new__(PentoolApp)


@pytest.mark.asyncio
async def test_captured_request_is_built_from_the_real_history_row() -> None:
    app = _bare_app()
    app._proxy_service = _FakeProxyService(
        rows=[
            {
                "id": 7,
                "method": "GET",
                "url": "https://api.example.com/login",
                "host": "api.example.com",
                "status_code": 200,
            },
            {
                "id": 6,
                "method": "CONNECT",
                "url": "https://api.example.com:443",
                "host": "api.example.com",
                "status_code": None,
            },
        ],
        entry={
            "id": 7,
            "method": "GET",
            "url": "https://api.example.com/login",
            "request_headers": {"Host": "api.example.com", "X-Real": "1"},
            "request_body": "",
        },
    )

    raw = await app._captured_raw_request("https://api.example.com/login")

    assert raw is not None
    assert raw.startswith("GET /login HTTP/1.1")
    assert "Host: api.example.com" in raw
    assert "X-Real: 1" in raw, "captured headers were dropped"


@pytest.mark.asyncio
async def test_visit_adds_the_host_to_target_and_returns_the_capture(monkeypatch) -> None:  # noqa: ANN001
    app = _bare_app()
    app._proxy = types.SimpleNamespace(is_running=True)
    added: list[ParsedRequest] = []
    fetched: list[list[str]] = []

    async def add_to_target(req):  # noqa: ANN202
        added.append(req)

    async def captured(url, **kwargs):  # noqa: ANN001, ANN202
        return "GET / HTTP/1.1\r\nHost: api.example.com\r\n\r\n"

    app._add_url_to_target_and_flush = add_to_target
    app._captured_raw_request = captured
    app._do_browser_fetch_sync = lambda urls: fetched.append(list(urls)) or True
    monkeypatch.setattr(
        "pentool.tui.mixins.auto_scope._force_scope_host",
        lambda host, _app: None,
    )

    raw = await app.visit_url_in_project("api.example.com")

    assert raw is not None and raw.startswith("GET / HTTP/1.1")
    from urllib.parse import urlparse

    assert [urlparse(req.url).hostname for req in added] == ["api.example.com"], "host never reached Target"
    assert fetched == [["https://api.example.com"]], "the host was not fetched through the proxy"


@pytest.mark.asyncio
async def test_visit_returns_none_when_nothing_was_captured(monkeypatch) -> None:  # noqa: ANN001
    app = _bare_app()
    app._proxy = types.SimpleNamespace(is_running=True)

    async def add_to_target(req):  # noqa: ANN001, ANN202
        return None

    async def captured(url, **kwargs):  # noqa: ANN001, ANN202
        return None

    app._add_url_to_target_and_flush = add_to_target
    app._captured_raw_request = captured
    app._do_browser_fetch_sync = lambda urls: False
    monkeypatch.setattr(
        "pentool.tui.mixins.auto_scope._force_scope_host",
        lambda host, _app: None,
    )

    assert await app.visit_url_in_project("api.example.com") is None


@pytest.mark.asyncio
async def test_repeater_receives_the_captured_request_or_a_plain_get_fallback() -> None:  # noqa: ANN001
    delivered: list[str] = []

    async def deliver(raw):  # noqa: ANN202
        delivered.append(raw)

    app = _bare_app()
    app.deliver_to_repeater = deliver

    async def captured_visit(url, **kwargs):  # noqa: ANN001, ANN202
        return "POST /login HTTP/1.1\r\nHost: api.example.com\r\n\r\n"

    app.visit_url_in_project = captured_visit
    await app._visit_url_for_repeater("https://api.example.com/login", "POST")
    assert delivered[0].startswith("POST /login HTTP/1.1")

    async def empty_visit(url, **kwargs):  # noqa: ANN001, ANN202
        return None

    app.visit_url_in_project = empty_visit
    await app._visit_url_for_repeater("https://api.example.com/", "GET")
    assert delivered[1].startswith("GET / HTTP/1.1"), "Repeater would open with an empty request"
    assert "Host: api.example.com" in delivered[1]
