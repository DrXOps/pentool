"""Smoke tests for the most recent changes:
- SearchBar: TargetToggle, toggle_target
- Repeater: ctrl+f via on_key, search in response
- Proxy: Show comments filter
- HttpStorage: has_comment in _build_where
- ResponseViewer: language=html/json/xml
- Repeater: cancel_node before switch_db
- Intruder: btn-pause removed
"""

import inspect

# NOTE: no manual `sys.path.insert(0, "pro")` here — pentool/__init__.py
# (_bootstrap_pro) extends the search path for the dev `pro/` submodule itself,
# and all imports in this file are FREE-package anyway. Explicit sys.path
# mutation was leftover from older layout and is handled centrally in the root
# tests/conftest.py if ever needed.


def test_search_bar_target_toggle():
    """toggle_target() actually flips _search_target request<->response
    (behaviour, not just "method exists")."""
    from textual.css.query import NoMatches
    from textual.message import Message

    from pentool.tui.widgets.search_bar import SearchBar

    # TargetToggle must be a Message so it can be posted/consumed.
    assert issubclass(SearchBar.TargetToggle, Message), "TargetToggle not a Message"

    # Unmounted widget: toggle_target() asks the DOM for the toggle label and
    # still flips its state when the label is absent. Absent means `NoMatches`,
    # which is exactly what the handler catches (ADR-6 item 4) — a widget built by
    # `__new__` skips `Widget.__init__`, so its DOM query would raise
    # `AttributeError` instead, and that is the test's artefact, not the app's.
    def _unmounted_query(selector, expect_type=None):
        raise NoMatches()

    sb = SearchBar.__new__(SearchBar)
    sb._search_target = "request"
    sb.query_one = _unmounted_query
    sb.toggle_target()
    assert sb._search_target == "response", "toggle_target did not flip to response"
    sb.toggle_target()
    assert sb._search_target == "request", "toggle_target did not flip back to request"


def test_repeater_on_key_ctrl_f():
    """ctrl+f for toggle_search is now in BINDINGS (replaced on_key)."""
    from pentool.tui.hotkeys.defaults import REPEATER_BINDINGS

    actions = {b.action for b in REPEATER_BINDINGS}
    assert "toggle_search" in actions, "toggle_search not bound via BINDINGS"
    from pentool.tui.screens.repeater.screen import RepeaterScreen

    assert hasattr(RepeaterScreen, "action_toggle_search"), "action_toggle_search missing"


def test_repeater_get_active_text_search_target():
    from pentool.tui.screens.repeater.screen import RepeaterScreen

    src = inspect.getsource(RepeaterScreen._get_active_text)
    assert "search_target" in src, "_get_active_text does not check search_target"
    assert any(x in src for x in ("ResponseViewer", "resp-viewer", "_viewer")), "no response viewer fallback"


def test_repeater_cancel_node_before_switch_db():
    from pentool.tui.screens.repeater.screen import RepeaterScreen

    src = inspect.getsource(RepeaterScreen.reload_from_project)
    assert "cancel_node" in src, "missing cancel_node before switch_db"
    assert "switch_db" in src, "switch_db not called in reload_from_project"


def test_proxy_filter_changed_reloads_table_with_comment_spec():
    """HTTP History reload receives the exact FilterSpec the Comments toggle emits.

    `on_btn_show_comments` / `_filter_show_comments` were replaced by the
    ProxyFilterBar `#fb-comments` toggle (its label/collect behaviour is covered
    in test_filter_bar_unified.py) plus this screen-level FilterChanged handler,
    which stores the spec on the HTTP history tab and schedules `_reload_table`
    with it.
    """
    from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec
    from pentool.tui.screens.proxy.screen import ProxyScreen
    from pentool.tui.widgets.proxy_filter_bar import ProxyFilterBar

    spec = FilterSpec(predicates=[FilterPredicate("comment", FilterOp.NOT_NULL, None)])
    screen = ProxyScreen()
    reloaded = []
    scheduled = []

    def _fake_reload_table(filters=None, *args, **kwargs):
        reloaded.append(filters)
        return "reload-worker"

    screen._reload_table = _fake_reload_table
    screen.run_worker = lambda work, *a, **k: scheduled.append(work)

    screen.on_proxy_filter_bar_filter_changed(ProxyFilterBar.FilterChanged(spec))

    assert screen._http.filters is spec
    assert reloaded == [spec], "history reload did not receive the comment FilterSpec"
    assert scheduled == ["reload-worker"], "reload worker was not scheduled"

    # Clearing the filter bar drops the stored spec and reloads unfiltered.
    screen.on_proxy_filter_bar_filter_changed(ProxyFilterBar.FilterChanged(FilterSpec()))
    assert screen._http.filters is None
    assert reloaded[-1] is None


def test_http_storage_build_where_has_comment():
    from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec

    # Comment filtering now goes through FilterPredicate with NOT_NULL
    spec = FilterSpec(predicates=[FilterPredicate("comment", FilterOp.NOT_NULL, None)])
    where, params = spec.to_sql()
    assert "COALESCE(comment, '') != ''" in where
    assert params == []


def test_response_viewer_language():
    from pentool.tui.widgets.request_editor import ResponseViewer

    src = inspect.getsource(ResponseViewer.load_response)
    assert "area.language" in src, "language not set on TextArea for html/json/xml"


def test_intruder_btn_pause_removed():
    from pentool.tui.screens.intruder.screen import IntruderScreen

    src = inspect.getsource(IntruderScreen.compose)
    assert "btn-pause" not in src, "btn-pause still present in Intruder toolbar"
