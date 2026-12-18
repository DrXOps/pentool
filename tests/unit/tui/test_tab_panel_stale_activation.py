"""Tabs must not take the app down when an activation outlives its tab (Intruder crash).

Textual resolves the active tab by querying its `ContentTab`; when a tab is removed in the same
message cycle as its activation message (project switch: `close_all()` then a new tab), that query
raises `NoMatches` inside Textual's own message handler and Textual treats it as fatal:

    FATAL EXCEPTION: No nodes match '#--content-tab-intruder-tab-1' on ContentTabs()

The panel now activates a tab only after its `ContentTab` exists, and tolerates a stale
activation for a tab that is already gone.
"""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.widgets import Tab, Tabs

from pentool.tui.widgets.tab_panel import TabbedContentPanel


class _Host(App):
    def compose(self) -> ComposeResult:
        yield TabbedContentPanel(id="test-tabs", tab_id_prefix="test-tab-", min_tabs=1)


async def _settle(pilot, cycles: int = 6) -> None:
    for _ in range(cycles):
        await pilot.pause()


async def _panel(pilot) -> TabbedContentPanel:
    panel = pilot.app.query_one(TabbedContentPanel)
    await _settle(pilot)
    return panel


def _content_tabs(panel: TabbedContentPanel):
    from textual.widgets._tabbed_content import ContentTabs

    return panel.tabs_content.get_child_by_type(ContentTabs)


async def test_a_stale_activation_is_ignored_instead_of_fatal() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        panel = await _panel(pilot)
        tab_id = panel.action_new_tab(name="one")
        await pilot.pause()
        tc = panel.tabs_content

        # An activation for a tab that is not in the tree at all: exactly what the queued
        # message from the removed Intruder tab looks like (before the fix this raised).
        from textual.widgets._tabbed_content import ContentTab

        stale = Tab("gone", id=ContentTab.add_prefix("gone-tab"))
        tc._on_tabs_tab_activated(Tabs.TabActivated(_content_tabs(panel), stale))
        await pilot.pause()

        assert tc.active == tab_id, "житевая вкладка остаётся активной"


async def test_a_queued_stale_activation_message_is_ignored_instead_of_fatal() -> None:
    """QA-BUG-1: the stale activation arrives through Textual's message pump.

    Textual dispatches `_on_tabs_tab_activated` for every class in the MRO, so the
    override must call the base handler once and stop the default action; otherwise
    the uncaught `NoMatches`/`ValueError` from the base handler still kills the app.
    """
    app = _Host()
    async with app.run_test() as pilot:
        panel = await _panel(pilot)
        tab_id = panel.action_new_tab(name="one")
        await pilot.pause()
        tc = panel.tabs_content

        from textual.widgets._tabbed_content import ContentTab

        stale = Tab("gone", id=ContentTab.add_prefix("gone-tab"))
        tc.post_message(Tabs.TabActivated(_content_tabs(panel), stale))
        await _settle(pilot)

        assert app._exception is None, f"stale activation crashed the app: {app._exception!r}"
        assert tc.active == tab_id, "житевая вкладка остаётся активной"


async def test_watching_a_removed_active_id_is_ignored() -> None:
    """QA-BUG-1: Textual 8.2.8 raises ValueError from ContentTabs.validate_active."""
    app = _Host()
    async with app.run_test() as pilot:
        panel = await _panel(pilot)
        tab_id = panel.action_new_tab(name="one")
        await pilot.pause()
        tc = panel.tabs_content

        # A queued activation for a removed tab: `_watch_active` asks ContentTabs to
        # activate an id that is no longer in the strip -> ValueError, must be swallowed.
        tc._watch_active("gone-tab")
        await _settle(pilot)

        assert app._exception is None
        assert tc.active == tab_id


async def test_set_active_waits_for_the_content_tab() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        panel = await _panel(pilot)
        tab_id = panel.action_new_tab(name="one")
        await pilot.pause()
        tc = panel.tabs_content

        # A tab id with no ContentTab must not be activated (and must not raise): the panel
        # retries on the next frame and never lets Textual look up a missing content tab.
        panel._set_active(tc, "test-tab-999")
        await pilot.pause()

        assert tc.active == tab_id


async def test_close_all_then_new_tab_leaves_a_consistent_panel() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        panel = await _panel(pilot)
        panel.action_new_tab(name="one")
        panel.action_new_tab(name="two")
        await pilot.pause()

        # The project-switch path that crashed Intruder: drop every pane, then create one.
        await panel.close_all(post_closed=False)
        new_id = panel.action_new_tab(name="restored")
        await pilot.pause()

        tc = panel.tabs_content
        assert panel.active_tab_id == new_id
        assert tc.active == new_id
        assert tc.get_tab(new_id) is not None


async def test_closing_the_active_tab_keeps_the_remaining_one_activatable() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        panel = await _panel(pilot)
        first = panel.action_new_tab(name="one")
        second = panel.action_new_tab(name="two")
        await _settle(pilot)

        # Two tabs created back-to-back: which one ends up active is Textual's business (the
        # first tab of a fresh Tabs instance is auto-activated while the second is still being
        # added). What must hold is a consistent panel: registry and the widget agree, and the
        # active id has a real ContentTab.
        tc = panel.tabs_content
        active = panel.active_tab_id
        assert active in {first, second}
        assert tc.active == active
        assert tc.get_tab(active) is not None

        # Closing the active tab leaves a live neighbour active and activatable.
        panel.action_close_tab()
        await _settle(pilot)

        remaining = panel._registry.ids
        assert len(remaining) == 1, "одна из двух вкладок должна остаться"
        new_active = panel.active_tab_id
        assert new_active == remaining[0]
        assert tc.active == new_active
        assert tc.get_tab(new_active) is not None
