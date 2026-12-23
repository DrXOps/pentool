"""BUG-41 (Scanner part): the scan target host lands in Target when the scan starts.

A scan that finds nothing used to leave Target/SiteMap empty: `SendUrlToTarget`
was only posted for URLs the spider discovered. `action_start_scan` must post
the normalised target host right after normalisation, before the scan runs.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from textual.widgets import Input, Tree

from pentool.core.license import LicenseInfo
from pentool.tui.app import PentoolApp

try:
    from pentool.tui.screens.scanner.screen import ScannerScreen
except ModuleNotFoundError:  # pragma: no cover - core CI only
    pytest.skip("PRO tree not checked out", allow_module_level=True)

PRO = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])


@pytest.fixture(autouse=True)
def _pro_license(monkeypatch):
    import pentool.core.license

    monkeypatch.setattr(pentool.core.license, "get_session_license", lambda: PRO)


async def _open_scanner(pilot) -> ScannerScreen:
    await pilot.pause()
    pilot.app.action_switch_module("scanner")
    screen = None
    for _ in range(120):
        await pilot.pause()
        candidate = pilot.app.module_screen("scanner")
        if candidate is not None and candidate._active_tab_id is not None:
            screen = candidate
            break
    assert screen is not None, "Scanner screen did not mount with an active tab"
    # The tab body mounts asynchronously after the active tab id exists; wait for
    # the target input instead of querying it in the same frame.
    for _ in range(200):
        await pilot.pause()
        tab_id = screen._active_tab_id
        if tab_id and screen.query(f"#target-input-{tab_id}"):
            return screen
    raise AssertionError(f"Scanner tab body did not mount (no #target-input-{screen._active_tab_id})")


async def _settle(pilot, frames: int = 120, until=None) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause()


def _tree_text(target) -> str:
    tree = target.query_one("#site-tree", Tree)
    parts: list[str] = []

    def walk(node) -> None:
        parts.append(str(node.label))
        for child in node.children:
            walk(child)

    walk(tree.root)
    return " ".join(parts)


@pytest.mark.asyncio
async def test_start_scan_puts_the_target_host_into_target_without_findings(monkeypatch) -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        tab_id = screen._active_tab_id
        screen.query_one(f"#target-input-{tab_id}", Input).value = "zero-findings.example"

        # The scan itself must not touch the network: this test is about the
        # Target/SiteMap side effect of starting a scan, and the scan finds nothing.
        api = MagicMock()
        api.save_tab = AsyncMock()
        monkeypatch.setattr(screen, "_get_or_create_api_for", lambda state, db_path: api)
        started: dict = {}

        def fake_run(targets, *args, **kwargs):
            started["targets"] = list(targets)

        monkeypatch.setattr(screen, "_run_active_scan", fake_run)

        screen.action_start_scan()
        await pilot.pause()
        assert started.get("targets") == ["https://zero-findings.example"], "the scan did not start"

        # The real app handler (`on_send_url_to_target`) mounts Target and adds the
        # host to the live SiteMap. Wait for it instead of assuming a frame count.
        def host_in_target() -> bool:
            target = app.module_screen("target")
            if target is None:
                return False
            try:
                if "zero-findings.example" not in target._get_api().get_hosts():
                    return False
                return "zero-findings.example" in _tree_text(target)
            except Exception:  # noqa: BLE001 — the screen may still be mounting
                return False

        await _settle(pilot, 200, until=host_in_target)

        target = app.module_screen("target")
        assert target is not None, "SendUrlToTarget did not mount the Target screen"
        assert "zero-findings.example" in target._get_api().get_hosts(), (
            "the scan target host did not reach the Target SiteMap"
        )
        assert "zero-findings.example" in _tree_text(target), "the host is not visible in the Target tree"


@pytest.mark.asyncio
async def test_start_scan_posts_send_url_to_target_for_each_normalised_target(monkeypatch) -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_scanner(pilot)
        tab_id = screen._active_tab_id
        screen.query_one(f"#target-input-{tab_id}", Input).value = "first.example, http://second.example:80/path"

        api = MagicMock()
        api.save_tab = AsyncMock()
        monkeypatch.setattr(screen, "_get_or_create_api_for", lambda state, db_path: api)
        monkeypatch.setattr(screen, "_run_active_scan", lambda targets, *a, **kw: None)
        posted: list[str] = []
        monkeypatch.setattr(screen, "_send_url_to_target", lambda url: posted.append(url))

        screen.action_start_scan()
        await pilot.pause()

        assert posted == [
            "https://first.example",
            "http://second.example/path",
        ], f"SendUrlToTarget was not posted for every normalised target: {posted}"
