"""`--url X --no-browser` must make ONE plain HTTP request through the proxy.

Documented as "one plain HTTP request through the proxy", but the seed gated the fetch on
`_pending_start_browser` alone: with `--no-browser` that is False, so the project + Target
were seeded and HTTP History stayed empty. The CLI sets only `_pending_start_browser = False`,
so "browser off" itself must take the plain-HTTP path.
"""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp


def _seeded_app(monkeypatch: pytest.MonkeyPatch, calls: list[tuple], *, explicit_flag: bool) -> PentoolApp:
    app = PentoolApp()
    app._skip_project_guard = True

    async def _noop_switch(path: str, is_new: bool = False) -> None:
        return None

    app._pm.switch_project_db_awaited = _noop_switch  # type: ignore[method-assign]
    monkeypatch.setattr(app, "_project_path_for_target", lambda url: "/tmp/no-browser.db")
    monkeypatch.setattr(app, "post_message", lambda *args, **kwargs: None)
    monkeypatch.setattr(app, "_start_proxy", lambda *, notify=False: None)
    monkeypatch.setattr("pentool.tui.mixins.auto_scope._force_scope_host", lambda host, _app: None)
    monkeypatch.setattr(
        app,
        "_do_http_fallback_fetch",
        lambda urls, proxy_url, ca_path: calls.append((tuple(urls), proxy_url, ca_path)) or True,
    )
    app._pending_start_browser = False
    if explicit_flag:
        app._pending_start_plain_http = True
    return app


@pytest.mark.asyncio
async def test_no_browser_seed_makes_one_plain_http_request(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple] = []
    app = _seeded_app(monkeypatch, calls, explicit_flag=True)

    await app._seed_pending_urls(["http://target.test/"])

    assert len(calls) == 1, "the seed skipped the plain HTTP request"
    assert calls[0][0] == ("http://target.test/",)
    assert calls[0][1].startswith("http://")


@pytest.mark.asyncio
async def test_cli_sets_only_browser_false_and_the_request_still_happens(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI sets only `_pending_start_browser = False` — that must be enough."""
    calls: list[tuple] = []
    app = _seeded_app(monkeypatch, calls, explicit_flag=False)

    await app._seed_pending_urls(["http://target.test/"])

    assert [c[0] for c in calls] == [("http://target.test/",)]
