"""Target tree: a Recon find is marked as such.

The Recon screen writes verified endpoints into the same site map as live traffic, so the
tree has to tell them apart — otherwise "found by recon" is invisible and the user cannot
answer "what did Recon actually give me?".

A filter button was tried in the header and dropped: the action row has nine slots for ten
screens' worth of actions, so a tenth button does not fit (caught by
`test_header_matches_spec`). Where the filter belongs is a product question — the data, the
badge and the details line are the part that has no alternative.
"""

from __future__ import annotations

from pentool.tui.app import PentoolApp
from pentool.utils.parser import ParsedRequest


async def _settle(pilot, cycles: int = 15) -> None:
    for _ in range(cycles):
        await pilot.pause()


def _leaf_labels(screen) -> list[str]:
    """Every leaf label in the tree, flattened (paths are nested by segments)."""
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


async def _open_target_with_mixed_finds(pilot):
    app = pilot.app
    await _settle(pilot)
    app.action_switch_module("target")
    await _settle(pilot, 25)
    screen = app.query_one("TargetScreen")

    screen.add_request_from_proxy(
        ParsedRequest(method="GET", url="http://mix.example/traffic-only", headers={"Host": "mix.example"})
    )
    api = screen._get_api()
    api.add_request(
        ParsedRequest(method="GET", url="http://mix.example/from-recon", headers={"Host": "mix.example"}),
        count=False,
        source="recon",
    )
    screen._refresh_tree()
    await _settle(pilot, 20)
    return screen


async def test_a_recon_find_carries_the_badge() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_target_with_mixed_finds(pilot)

        labels = _leaf_labels(screen)
        assert any("🛰" in label and "from-recon" in label for label in labels), labels
        assert any("traffic-only" in label and "🛰" not in label for label in labels), labels


async def test_the_badge_does_not_hide_the_endpoint() -> None:
    """The mark is a badge, not a filter: both finds stay in the tree."""
    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        screen = await _open_target_with_mixed_finds(pilot)

        labels = " ".join(_leaf_labels(screen))
        assert "from-recon" in labels
        assert "traffic-only" in labels
