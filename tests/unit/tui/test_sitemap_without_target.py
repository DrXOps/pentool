"""The site map grows even when the lazy Target screen is not mounted.

The owner reported that the site map does not fill up. Captured requests reached the map only through
`TargetScreen`; the screen is created lazily, so with the user in Proxy/Dashboard the map
stopped growing entirely. The app now feeds the project's `TargetAPI` directly.
"""

from __future__ import annotations

import types

from pentool.tui.app import PentoolApp
from pentool.tui.messages import SendToTarget


def _req(url: str = "https://a.example/x?y=1"):
    return types.SimpleNamespace(method="GET", url=url, headers={"Host": "a.example"}, body="")


def test_send_to_target_falls_back_to_the_api_without_the_screen(monkeypatch) -> None:
    app = object.__new__(PentoolApp)
    app._get_target_screen = lambda: None  # type: ignore[method-assign]
    added: list = []
    app._add_request_to_sitemap = lambda req: added.append(req) or True  # type: ignore[method-assign]

    app.on_send_to_target(SendToTarget(_req()))  # type: ignore[arg-type]

    assert added, "запрос не дошёл до сайтмапа: Target-экран не смонтирован, и всё потеряно"


def test_captured_request_reaches_the_project_api(monkeypatch) -> None:
    """`_add_request_to_sitemap` converts the capture and calls the project's TargetAPI."""
    app = object.__new__(PentoolApp)
    calls: list[str] = []

    class _Api:
        def add_request(self, parsed, count: bool = True) -> None:  # noqa: ARG002
            calls.append(parsed.url)

    monkeypatch.setattr(PentoolApp, "_sitemap_api_for_project", lambda _self: _Api())
    monkeypatch.setattr(PentoolApp, "_schedule_sitemap_save", lambda _self, _api: None)

    assert app._add_request_to_sitemap(_req()) is True
    assert calls == ["https://a.example/x?y=1"]


def test_without_a_project_nothing_is_written() -> None:
    app = object.__new__(PentoolApp)
    app._sitemap_api_cache = None
    app._sitemap_db = ""

    class _Cfg:
        pass

    assert app._sitemap_api_for_project() is None
