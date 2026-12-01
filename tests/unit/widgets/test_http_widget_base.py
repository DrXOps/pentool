"""The HTTP panels must inherit their event layer — the context menu lives there.

Owner report (2026-12-01): the context menu does not open in Repeater. The cause was not
the Repeater: `HttpView`, `RequestEditor` and `ResponseViewer` had stopped inheriting `_BaseHttpWidget`,
the class that turns a right-click / Ctrl+click into a `ContextMenuRequest`. As a *sibling*
of those panels instead of a base, it was dead code: nothing posted the message, so the
screens' `on__base_http_widget_context_menu_request` handlers could never fire. The same
breakage silenced double-click word selection and dropped `request_editor.tcss`
(`DEFAULT_CSS` lives on that class).

These tests fail on the sibling shape and pass on the mixin shape.
"""

from __future__ import annotations

import pytest

from pentool.tui.widgets.content_panel import ContentPanel
from pentool.tui.widgets.request_editor import (
    HttpView,
    RequestEditor,
    ResponseViewer,
    _BaseHttpWidget,
)


@pytest.mark.parametrize("widget", [HttpView, RequestEditor, ResponseViewer])
def test_the_event_layer_is_in_the_bases(widget: type) -> None:
    """A sibling class nobody inherits from is dead code — that was the bug."""
    assert issubclass(widget, _BaseHttpWidget), f"{widget.__name__} lost its event layer"
    assert widget.on_event is _BaseHttpWidget.on_event


@pytest.mark.parametrize("widget", [HttpView, RequestEditor, ResponseViewer])
def test_the_panels_stay_content_panels(widget: type) -> None:
    """The mixin is additive: the panel's own behaviour (clipboard, buttons) must stay."""
    assert issubclass(widget, ContentPanel), f"{widget.__name__} is no longer a ContentPanel"


def test_the_context_menu_handler_name_still_matches() -> None:
    """Screens declare the handler by Textual's dispatch name (ADR-3).

    Textual derives it from the message's qualname; renaming the message or moving it out
    of `_BaseHttpWidget` silently disconnects every screen handler, which stays invisible
    until a user right-clicks.
    """
    from pentool.tui.screens.intruder.screen import IntruderScreen
    from pentool.tui.screens.proxy.screen import ProxyScreen
    from pentool.tui.screens.repeater.screen import RepeaterScreen

    handler = _BaseHttpWidget.ContextMenuRequest.handler_name
    assert handler == "on__base_http_widget_context_menu_request", handler
    for screen in (RepeaterScreen, ProxyScreen, IntruderScreen):
        assert hasattr(screen, handler), f"{screen.__name__} would not catch the context menu"


def test_the_widget_stylesheet_is_back() -> None:
    """`request_editor.tcss` was unreachable while the class was a sibling."""
    css = HttpView.DEFAULT_CSS
    assert "HttpView" in css and "HttpView TextArea" in css, "request_editor.tcss is not applied"
