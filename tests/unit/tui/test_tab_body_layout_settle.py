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
    from unittest.mock import Mock, patch

    from textual.css.query import NoMatches

    screen = object.__new__(IntruderScreen)
    query = Mock(side_effect=NoMatches("no body"))
    screen.query_one = query  # type: ignore[method-assign]
    screen.call_after_refresh = Mock()  # type: ignore[attr-defined]
    with patch("pentool.tui.screens.intruder.screen.logger") as mock_logger:
        result = screen._settle_tab_body("gone")  # must not raise

    # The body lookup was attempted once; the missing body is a quiet no-op:
    # no retry scheduled, no error logged, no exception escaped.
    query.assert_called_once_with("#tab-body-gone")
    assert result is None
    screen.call_after_refresh.assert_not_called()
    mock_logger.debug.assert_not_called()


class _Size:
    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height


class _GeometryBody(_Body):
    """A body that reports the Textual region (0×0 while its pane is hidden)."""

    def __init__(self, region: _Size) -> None:
        super().__init__([])
        self.region = region


def test_zero_sized_body_is_deferred_until_layout_gives_it_a_size() -> None:
    """Refreshing at 0×0 is a no-op; the settle must wait for a real region."""
    body = _GeometryBody(_Size(0, 0))
    screen = _fake_screen(IntruderScreen, body)
    scheduled: list[tuple] = []
    screen.call_after_refresh = lambda *a, **k: scheduled.append(a)  # type: ignore[attr-defined]

    screen._settle_tab_body("intruder-tab-1")

    assert body.refreshed is None, "a 0×0 body must not be 'settled' into the void"
    assert scheduled and scheduled[0][0] == screen._settle_tab_body
    assert scheduled[0][2] == 3, "the retry must reduce the attempt budget"

    # The next frame gives the body a size: now the pass actually runs.
    body.region = _Size(80, 20)
    screen._settle_tab_body("intruder-tab-1", scheduled[0][2])
    assert body.refreshed is True


def test_proxy_zero_sized_body_is_deferred_too() -> None:
    body = _GeometryBody(_Size(0, 0))
    screen = _fake_screen(ProxyScreen, body)
    scheduled: list[tuple] = []
    screen.call_after_refresh = lambda *a, **k: scheduled.append(a)  # type: ignore[attr-defined]

    screen._settle_tab_body("tab-http-history")

    assert body.refreshed is None
    assert scheduled and scheduled[0][2] == 3


def test_layout_settle_marks_a_zero_sized_screen_without_arming_table_dimensions() -> None:
    """At 0×0 the pass marks the tree but must not arm a table flag that is
    consumed by a layout that cannot paint anything yet."""
    from pentool.tui.app import PentoolApp

    app = object.__new__(PentoolApp)

    class _Table:
        def __init__(self) -> None:
            self._require_update_dimensions = False
            self.refreshed = False

        def refresh(self, layout: bool = False) -> None:
            self.refreshed = True

    table = _Table()

    class _Screen:
        region = _Size(0, 0)

        def __init__(self) -> None:
            self.refreshed = False
            self.children = []
            self.widgets = [table]

        def refresh(self, layout: bool = False) -> None:
            self.refreshed = True

        def query(self, _selector: str):
            return self.widgets

    screen = _Screen()
    PentoolApp._settle_layout(app, screen)
    assert screen.refreshed is True, "the screen itself is marked for layout"
    assert table._require_update_dimensions is False, "not armed at 0×0"

    screen.region = _Size(156, 35)
    PentoolApp._settle_layout(app, screen)
    assert table._require_update_dimensions is True, "armed once the screen has a size"
