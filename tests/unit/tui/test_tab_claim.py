"""Base layer: a request sent to a module claims the untouched example tab.

Owner decision (2026-12-02): the "example" tab a module opens with is scaffolding, not a
document. A request arriving from another module takes its place (no second, inactive tab).
If the user opened the module themselves, that tab stays.

The rule lives in `TabbedContentPanel`, so Scanner, Repeater and Intruder all get it.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest


@dataclass
class _State:
    tab_id: str = ""
    tab_uid: str = ""
    name: str = ""
    target: str = ""


@pytest.fixture
def panel():
    from pentool.tui.widgets.tab_panel import TabbedContentPanel

    p = TabbedContentPanel(id="claim-tabs", tab_id_prefix="claim-tab-", min_tabs=1)
    from unittest.mock import MagicMock

    mock_tc = MagicMock()
    mock_tc.query.return_value = False  # `#tabs-list` not ready -> the deferred path
    p.query_one = lambda *_a, **_k: mock_tc  # type: ignore[method-assign]
    p.call_after_refresh = lambda fn, *a, **kw: fn(*a, **kw)  # type: ignore[method-assign]
    p._test_messages = []
    p.post_message = lambda msg: p._test_messages.append(msg)  # type: ignore[method-assign]
    p.set_default_state_factory(lambda tab_id, name: _State(tab_id="", name=name))
    return p


def _closed(panel) -> list[str]:
    from pentool.tui.widgets.tab_panel import TabbedContentPanel

    return [msg.tab_id for msg in panel._test_messages if isinstance(msg, TabbedContentPanel.TabClosed)]


def test_an_untouched_single_tab_is_replaced(panel) -> None:
    panel.set_pristine_predicate(lambda state: not state.target.strip())
    first = panel.action_new_tab(name="Example")

    claimed = panel.claim_or_create(lambda: panel.action_new_tab(name="Scan 1"))

    assert first in _closed(panel), "the example tab was not closed: the request would land in a second one"
    assert claimed != first
    assert panel.tab_count == 1, "exactly one tab must remain — the new one"
    assert panel.active_tab_id == claimed, "the new tab must become active"


def test_an_edited_tab_survives(panel) -> None:
    """The user's own work is never thrown away by an incoming request."""
    panel.set_pristine_predicate(lambda state: not state.target.strip())
    first = panel.action_new_tab(name="Example")
    panel.get_state(first).target = "example.com"

    claimed = panel.claim_or_create(lambda: panel.action_new_tab(name="Scan 1"))

    assert _closed(panel) == [], "a tab with the user data was closed"
    assert panel.tab_count == 2
    assert claimed != first


def test_several_tabs_are_never_reclaimed(panel) -> None:
    panel.set_pristine_predicate(lambda state: not state.target.strip())
    panel.action_new_tab(name="One")
    panel.action_new_tab(name="Two")

    panel.claim_or_create(lambda: panel.action_new_tab(name="Three"))

    assert _closed(panel) == []
    assert panel.tab_count == 3


def test_without_a_predicate_nothing_is_reclaimed(panel) -> None:
    """A screen that never says which tab is scaffolding keeps its tabs."""
    panel.action_new_tab(name="Example")

    panel.claim_or_create(lambda: panel.action_new_tab(name="Scan 1"))

    assert _closed(panel) == []
    assert panel.tab_count == 2


def test_a_broken_predicate_keeps_the_request(panel) -> None:
    def boom(_state) -> bool:
        raise RuntimeError("predicate failure")

    panel.set_pristine_predicate(boom)
    panel.action_new_tab(name="Example")

    claimed = panel.claim_or_create(lambda: panel.action_new_tab(name="Scan 1"))

    assert _closed(panel) == [], "a broken predicate closed the tab"
    assert claimed, "the request was lost"
