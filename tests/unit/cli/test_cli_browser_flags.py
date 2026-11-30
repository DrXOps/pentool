"""`--url` means "open in the built-in browser"; `--smart`/`--real` are gone.

Owner decision (2026-11-30): two extra flags for one behaviour were confusing — `--smart` was
the only trigger of the browser fetch and `--real` never existed in the CLI at all. Now:

* `--url` opens the target in the built-in browser and captures the traffic;
* `--no-browser` opts out: one plain HTTP request through the proxy (no JS);
* the browser is installed only with consent, and if it is missing the TUI says so and falls
  back honestly; `--headless --crawl` without it is a hard error (a scan without JS must not
  look complete).
"""

from __future__ import annotations

from unittest.mock import patch

from click.testing import CliRunner

from pentool.cli.main import cli


def test_smart_flag_is_gone() -> None:
    result = CliRunner().invoke(cli, ["--smart", "--url", "http://example.com"])

    assert result.exit_code != 0
    assert "no such option" in result.output.lower() or "no such option" in str(result.exception).lower()


def test_no_browser_flag_is_accepted() -> None:
    """--url --no-browser must reach the TUI with the browser switched off."""
    with patch("pentool.tui.app.PentoolApp") as app_cls:
        app = app_cls.return_value
        result = CliRunner().invoke(cli, ["--url", "http://example.com", "--no-browser"])

    assert result.exit_code == 0, result.output
    assert app._pending_start_urls == ["http://example.com"]
    assert app._pending_start_browser is False


def test_url_opens_the_browser_by_default() -> None:
    with (
        patch("pentool.utils.lightpanda.is_lightpanda_available", return_value=True),
        patch("pentool.tui.app.PentoolApp") as app_cls,
    ):
        app = app_cls.return_value
        result = CliRunner().invoke(cli, ["--url", "http://example.com"])

    assert result.exit_code == 0, result.output
    assert app._pending_start_browser is True


def test_missing_browser_falls_back_with_a_notice() -> None:
    with (
        patch("pentool.utils.lightpanda.ensure_lightpanda_with_consent"),
        patch("pentool.utils.lightpanda.is_lightpanda_available", return_value=False),
        patch("pentool.tui.app.PentoolApp") as app_cls,
    ):
        app = app_cls.return_value
        result = CliRunner().invoke(cli, ["--url", "http://example.com"], catch_exceptions=False)

    assert app._pending_start_browser is False
    assert "not installed" in result.output


def test_headless_crawl_without_the_browser_is_an_error() -> None:
    with patch("pentool.utils.lightpanda.is_lightpanda_available", return_value=False):
        result = CliRunner().invoke(cli, ["--url", "http://example.com", "--headless", "--crawl"])

    assert result.exit_code != 0
    assert "--install-browser" in result.output
