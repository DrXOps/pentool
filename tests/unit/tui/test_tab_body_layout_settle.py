"""A freshly mounted tab body is re-laid out, so it appears whole on the first frame.

Owner report (2026-12-04): opening Intruder showed only the header, the tab title and
the top of the upper blocks; switching to another tab and back made the rest appear.
The body is mounted while its pane is still being revealed, so Textual laid it out at
a zero size and only the part that later invalidated was painted. The module screen
already gets this nudge after a hidden mount (`PentoolApp._settle_layout`); a tab body
mounts after that and needs its own.
"""

from __future__ import annotations

from pentool.tui.screens.intruder.screen import IntruderScreen
from pentool.tui.screens.proxy.screen import ProxyScreen


class _Child:
    """A block inside the body: it can be refreshed and may carry table dimensions."""

    def __init__(self, with_dimensions: bool = False) -> None:
        self.refreshed: bool | None = None
        if with_dimensions:
            self._require_update_dimensions = False

    def refresh(self, layout: bool = False) -> None:
        self.refreshed = layout


class _Body:
    def __init__(self, children: list[_Child]) -> None:
        self._children = children
        self.refreshed: bool | None = None

    def refresh(self, layout: bool = False) -> None:
        self.refreshed = layout

    def query(self, _selector: str):
        return self._children


def _fake_screen(cls, body: _Body):
    screen = object.__new__(cls)
    screen.query_one = lambda *_a, **_k: body  # type: ignore[method-assign]
    return screen


def test_intruder_settles_a_fresh_tab_body() -> None:
    children = [_Child(), _Child(with_dimensions=True)]
    body = _Body(children)
    screen = _fake_screen(IntruderScreen, body)

    screen._settle_tab_body("intruder-tab-1")

    assert body.refreshed is True, "the body itself must re-layout"
    for child in children:
        assert child.refreshed is True, "every block must repaint after the mount"
    assert children[1]._require_update_dimensions is True, "a table must recompute its dimensions"


def test_proxy_settles_a_fresh_sub_tab_body() -> None:
    children = [_Child()]
    body = _Body(children)
    screen = _fake_screen(ProxyScreen, body)

    screen._settle_tab_body("tab-http-history")

    assert body.refreshed is True
    assert children[0].refreshed is True


def test_missing_body_is_not_an_error() -> None:
    """The pane may already be gone (tab closed during the mount) — stay quiet."""
    from textual.css.query import NoMatches

    screen = object.__new__(IntruderScreen)

    def _raise(*_a, **_k):
        raise NoMatches("no body")

    screen.query_one = _raise  # type: ignore[method-assign]
    screen._settle_tab_body("gone")  # must not raise
