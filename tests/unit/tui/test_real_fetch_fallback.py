"""`--url` must not silently create an empty project.

The complaint "automatic interception with --url does not work" had two causes: the flag was
renamed more than once (the old name disappeared while the command still launched a project
without interception), and traffic was pulled only by the Lightpanda binary — if it is absent,
the browser fetch returned False without making a single request.

Owner decision (2026-11-30): one entry point — `--url` opens the target in the built-in browser,
`--no-browser` opts out (one plain HTTP request through the proxy). These tests pin the contract
and the fallback behaviour.
"""

from __future__ import annotations

import types

import pytest

from pentool.tui.app import PentoolApp


def test_only_url_enables_the_browser() -> None:
    """`--real` and `--smart` are gone; `--no-browser` is the single opt-out."""
    from pentool.cli.main import cli

    names = {param.name for param in cli.params}
    assert "cli_real" not in names
    assert "cli_smart" not in names
    assert "cli_no_browser" in names
    assert "cli_install_browser" in names


@pytest.mark.asyncio
async def test_missing_lightpanda_uses_the_http_fallback(monkeypatch) -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    app._proxy = types.SimpleNamespace(is_running=True, host="127.0.0.1", port=8080)

    seen: dict[str, object] = {}

    def fake_fallback(urls, proxy_url, ca_path):  # noqa: ANN001 - test double
        seen["urls"] = list(urls)
        seen["proxy_url"] = proxy_url
        return True

    monkeypatch.setattr(app, "_do_http_fallback_fetch", fake_fallback)
    monkeypatch.setattr("pentool.utils.lightpanda.find_lightpanda_binary", lambda: None)

    ok = app._do_browser_fetch_sync(["http://example.invalid/"])

    assert ok is True, "без Lightpanda фетч обязан идти HTTP-фолбэком, а не возвращать False"
    assert seen["urls"] == ["http://example.invalid/"]
    assert seen["proxy_url"] == "http://127.0.0.1:8080"


@pytest.mark.asyncio
async def test_fallback_reports_failure_when_nothing_was_captured(monkeypatch) -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    app._proxy = types.SimpleNamespace(is_running=True, host="127.0.0.1", port=8080)
    monkeypatch.setattr(app, "_do_http_fallback_fetch", lambda *a, **kw: False)
    monkeypatch.setattr("pentool.utils.lightpanda.find_lightpanda_binary", lambda: None)

    assert app._do_browser_fetch_sync(["http://example.invalid/"]) is False
