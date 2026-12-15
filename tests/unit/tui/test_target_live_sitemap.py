"""Target shows Recon/Proxy findings live - one SiteMap for the whole project.

Owner report (2026-12-15): "the site map does not fill Target in real time".
Root cause: the Target screen had its own private `TargetAPI` (its own
in-memory SiteMap), while Recon and the proxy feed wrote into the app's shared
instance; the tree only saw the DB after a remount. Now the screen uses the
shared instance and a mounted tree is repainted when a Recon find arrives.
"""

from __future__ import annotations

import asyncio

from pentool.tui.app import PentoolApp
from pentool.utils.parser import ParsedRequest


async def _settle(pilot, cycles: int = 20) -> None:
    for _ in range(cycles):
        await pilot.pause()


def _leaf_labels(screen) -> list[str]:
    from textual.widgets import Tree

    tree = screen.query_one("#site-tree", Tree)
    labels: list[str] = []

    def walk(node) -> None:
        for child in node.children:
            if child.children:
                walk(child)
            else:
                labels.append(str(child.label))

    walk(tree.root)
    return labels


async def test_target_uses_the_shared_project_site_map() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        await _settle(pilot)
        app.mark_screen_stale("target")  # what opening a project does for a lazy screen
        app.action_switch_module("target")
        await _settle(pilot, 30)
        screen = app.query_one("TargetScreen")

        shared = app._sitemap_api_for_project()
        assert shared is not None, "the app has no shared site map for the open project"
        assert screen._get_api() is shared, (
            "Target created a private SiteMap - Recon/Proxy writes would never reach the tree"
        )
        assert screen._api_shared is True


async def test_a_recon_find_repaints_a_mounted_target_tree() -> None:
    from pentool.core.event_bus import get_event_bus
    from pentool.core.events import ReconDiscovered

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        await _settle(pilot)
        app.mark_screen_stale("target")
        app.action_switch_module("target")
        await _settle(pilot, 30)
        screen = app.query_one("TargetScreen")
        api = screen._get_api()

        api.add_request(
            ParsedRequest(method="GET", url="https://live.example/api/new", headers={"Host": "live.example"}),
            count=False,
            source="recon",
        )
        get_event_bus().emit(ReconDiscovered(host="live.example", path="/api/new", method="GET"))
        await asyncio.sleep(0.6)
        await _settle(pilot, 20)

        labels = " ".join(_leaf_labels(screen))
        assert "new" in labels, f"the tree was not repainted for the live find: {labels}"


async def test_target_mounted_later_shows_hosts_collected_while_it_was_hidden() -> None:
    """Recon ran while Target was lazy: its nodes were only in memory."""
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        await _settle(pilot)
        shared = app._sitemap_api_for_project()
        shared.add_request(
            ParsedRequest(method="GET", url="https://hidden.example/from-run", headers={"Host": "hidden.example"}),
            count=False,
            source="recon",
        )

        app.mark_screen_stale("target")
        app.action_switch_module("target")
        await _settle(pilot, 40)
        screen = app.query_one("TargetScreen")

        labels = " ".join(_leaf_labels(screen))
        assert "from-run" in labels, f"nodes gathered before Target mounted are missing: {labels}"
        assert screen._get_api() is shared
