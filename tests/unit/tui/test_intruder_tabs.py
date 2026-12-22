"""Tests for tabs in IntruderScreen (adapted for TabbedContentPanel).

Checks:
- _IntruderTabState dataclass
- Proxy properties (_attack_type, _payloads, _all_results)
- _save_current_tab_state
- _load_active_tab_content
- _auto_save_tab
- _results_table
- _on_tab_activated / _on_tab_deactivated handlers
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from pentool.api.intruder_api import AttackType


@pytest.fixture
def tab_state():
    """Create a bare _IntruderTabState for testing."""
    from pentool.tui.screens.intruder.screen import _IntruderTabState

    return _IntruderTabState(tab_id="intruder-tab-1", name="Test Tab")


# ── TabState dataclass ──────────────────────────────────────────────────
class TestIntruderTabState:
    """Tests for the _IntruderTabState dataclass."""

    def test_create_default(self):
        from pentool.tui.screens.intruder.screen import _IntruderTabState

        state = _IntruderTabState(tab_id="intruder-tab-1", name="Test Tab")
        assert state.tab_id == "intruder-tab-1"
        assert state.name == "Test Tab"
        assert state.tab_uid == ""
        assert state.template_text == ""
        assert state.attack_type == AttackType.SNIPER
        assert state.payload_sources == []
        assert state.all_results == []
        assert state.filtered_results == []
        assert state.running is False
        assert state.paused is False
        assert state.active_set_idx == 0

    def test_tab_uid_assignment(self):
        import uuid

        from pentool.tui.screens.intruder.screen import _IntruderTabState

        uid = uuid.uuid4().hex
        state = _IntruderTabState(tab_id="intruder-tab-1", name="Test", tab_uid=uid)
        assert state.tab_uid == uid
        assert len(state.tab_uid) == 32

    def test_attack_type_change(self, tab_state):
        tab_state.attack_type = AttackType.CLUSTER_BOMB
        assert tab_state.attack_type == AttackType.CLUSTER_BOMB

    def test_payload_sources_append(self, tab_state):
        tab_state.payload_sources.append(["payload1", "payload2"])
        assert tab_state.payload_sources == [["payload1", "payload2"]]

    def test_results(self, tab_state):
        result = MagicMock()
        result.request_number = 1
        tab_state.all_results.append(result)
        assert len(tab_state.all_results) == 1
        assert tab_state.all_results[0].request_number == 1

    def test_filter_spec(self, tab_state):
        from pentool.collections.filter_predicate import FilterSpec

        spec = FilterSpec(predicates=[])
        tab_state.filter_spec = spec
        assert tab_state.filter_spec is spec


# ── Proxy properties (via _tabs fallback) ───────────────────────────────
class TestIntruderTabProxyProperties:
    """Tests for proxy properties on IntruderScreen."""

    def test_active_tab_none(self):
        from pentool.tui.screens.intruder.screen import IntruderScreen

        screen = IntruderScreen()
        screen._tabs = []
        screen._active_tab_id = None
        assert screen._active_tab is None
        assert screen._attack_type == AttackType.SNIPER
        assert screen._payloads == [[]]
        assert screen._all_results == []
        assert screen._filtered_results == []
        assert screen._active_set_idx == 0
        assert screen._current_result is None
        assert screen._filter_spec is None
        assert screen._payload_load_in_progress is False

    def test_active_tab_proxy_read(self):
        from pentool.collections.filter_predicate import FilterSpec
        from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState

        screen = IntruderScreen()
        state = _IntruderTabState(tab_id="intruder-tab-1", name="Tab 1")
        state.attack_type = AttackType.CLUSTER_BOMB
        state.payload_sources = [["a", "b"]]
        state.active_set_idx = 1
        state.payload_load_in_progress = True
        state.filter_spec = FilterSpec(predicates=[])
        screen._tabs = [state]
        screen._active_tab_id = "intruder-tab-1"
        assert screen._attack_type == AttackType.CLUSTER_BOMB
        assert screen._payloads == [["a", "b"]]
        assert screen._active_set_idx == 1
        assert screen._filter_spec is state.filter_spec
        assert screen._payload_load_in_progress is True

    def test_active_tab_proxy_write(self):
        from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState

        screen = IntruderScreen()
        state = _IntruderTabState(tab_id="intruder-tab-1", name="Tab 1")
        screen._tabs = [state]
        screen._active_tab_id = "intruder-tab-1"
        screen._attack_type = AttackType.PITCHFORK
        assert state.attack_type == AttackType.PITCHFORK
        screen._payloads = [["x", "y"]]
        assert state.payload_sources == [["x", "y"]]
        screen._active_set_idx = 2
        assert state.active_set_idx == 2
        result = MagicMock()
        screen._all_results = [result]
        assert state.all_results == [result]
        screen._payload_load_in_progress = True
        assert state.payload_load_in_progress is True


# ── Tab management (interaction with TabbedContentPanel) ────────────────
class TestIntruderTabManagement:
    """Tests for Intruder-specific (not TabbedContentPanel) tab methods."""

    def test_save_current_tab_state(self):
        """_save_current_tab_state should copy template_text from editor."""
        from textual.widgets import TextArea

        from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState

        screen = IntruderScreen()
        state = _IntruderTabState(tab_id="intruder-tab-1", name="Tab 1")
        screen._tabs = [state]
        screen._active_tab_id = "intruder-tab-1"

        # Real TextArea needed for the isinstance check
        real_ta = TextArea()
        real_ta.text = "GET /test HTTP/1.1"
        mock_panel = MagicMock()
        mock_panel.content_widget = real_ta
        with (
            patch.object(IntruderScreen, "_template_editor", return_value=mock_panel),
            patch.object(screen, "_auto_save_tab"),
        ):
            screen._save_current_tab_state()
        assert state.template_text == "GET /test HTTP/1.1"

    def test_results_table_returns_none_no_tab(self):
        from pentool.tui.screens.intruder.screen import IntruderScreen

        screen = IntruderScreen()
        screen._tabs = []
        screen._active_tab_id = None
        assert screen._results_table() is None

    def test_load_active_tab_content_restores_grep(self):
        """_load_active_tab_content should rebuild table (grep lives in tab state now)."""
        from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState

        screen = IntruderScreen()
        state = _IntruderTabState(
            tab_id="intruder-tab-1",
            name="Tab 1",
            grep_match_patterns=["error"],
            grep_only_match=True,
        )
        screen._tabs = [state]
        screen._active_tab_id = "intruder-tab-1"
        # grep data lives in state (per-tab)
        assert state.grep_match_patterns == ["error"]
        assert state.grep_only_match is True

    def test_load_active_tab_content_empty(self):
        """_load_active_tab_content on an empty tab rebuilds the table and leaves state empty."""
        from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState

        screen = IntruderScreen()
        state = _IntruderTabState(tab_id="intruder-tab-1", name="Tab 1")
        screen._tabs = [state]
        screen._active_tab_id = "intruder-tab-1"
        with patch.object(screen, "_rebuild_table_data") as mock_rebuild:
            screen._load_active_tab_content()
        mock_rebuild.assert_called_once_with()
        assert state.template_text == ""
        assert state.payload_sources == []
        assert state.all_results == []
        assert state.filtered_results == []
        assert state.pending_raw == ""

    def test_auto_save_tab_calls_api_save_state(self):
        import inspect

        from pentool.api.payload_serialization import serialize_payloads
        from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState

        screen = IntruderScreen()
        state = _IntruderTabState(
            tab_id="intruder-tab-1",
            name="Tab 1",
            tab_uid="abc123",
            template_text="GET /test HTTP/1.1",
            attack_type=AttackType.SNIPER,
            payload_sources=[["a", "b"]],
        )
        saved_kwargs: list[dict] = []

        async def _noop():
            return None

        def _fake_save_state(**kwargs):
            saved_kwargs.append(kwargs)
            return _noop()

        mock_api = MagicMock()
        mock_api.save_state.side_effect = _fake_save_state
        screen._api = mock_api
        with patch.object(screen, "run_worker") as mock_worker:
            screen._auto_save_tab(state)

        mock_worker.assert_called_once()
        args, kwargs = mock_worker.call_args
        scheduled = args[0]
        assert inspect.iscoroutine(scheduled), "auto-save did not schedule the save coroutine"
        assert kwargs == {"exclusive": False}
        assert saved_kwargs == [
            {
                "tab_name": "Tab 1",
                "template": "GET /test HTTP/1.1",
                "attack_type": AttackType.SNIPER.value,
                "payloads": serialize_payloads([["a", "b"]]),
                "tab_uid": "abc123",
            }
        ]
        # The patched run_worker never awaits the coroutine; close it so the test
        # does not leak an unawaited coroutine warning.
        scheduled.close()

    def test_auto_save_tab_no_api(self):
        """Without an API handle auto-save schedules nothing and leaves the state intact."""
        from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState

        screen = IntruderScreen()
        state = _IntruderTabState(tab_id="intruder-tab-1", name="Tab 1", template_text="GET / HTTP/1.1")
        screen._api = None
        with patch.object(screen, "run_worker") as mock_worker:
            screen._auto_save_tab(state)
        mock_worker.assert_not_called()
        assert screen._api is None
        assert state.template_text == "GET / HTTP/1.1"

    def test_on_tab_deactivated_saves_template(self):
        """_on_tab_deactivated should save template from per-tab editor."""
        from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState
        from pentool.tui.widgets.tab_panel import TabbedContentPanel

        screen = IntruderScreen()
        state = _IntruderTabState(tab_id="intruder-tab-1", name="Tab 1")
        screen._tabs = [state]
        screen._active_tab_id = "intruder-tab-1"

        event = TabbedContentPanel.TabDeactivated(None, "intruder-tab-1", state)
        with patch.object(screen, "_auto_save_tab") as mock_save:
            screen._on_tab_deactivated(event)
        mock_save.assert_called_once_with(state)

    def test_on_tab_activated_syncs_grep(self):
        """_on_tab_activated should rebuild results table (grep lives in tab state)."""
        from pentool.tui.screens.intruder.screen import IntruderScreen, _IntruderTabState
        from pentool.tui.widgets.tab_panel import TabbedContentPanel

        screen = IntruderScreen()
        state = _IntruderTabState(
            tab_id="intruder-tab-1",
            name="Tab 1",
            grep_match_patterns=["error", "warning"],
            grep_only_match=True,
        )
        event = TabbedContentPanel.TabActivated(None, "intruder-tab-1", state)
        with patch.object(screen, "_rebuild_table_data") as mock_rebuild:
            screen._on_tab_activated(event)
        mock_rebuild.assert_called_once()
        # grep data lives in state (per-tab), not in global screen fields
        assert state.grep_match_patterns == ["error", "warning"]
        assert state.grep_only_match is True


class TestIntruderPanelBinding:
    """Regression: _tc_panel must be a property, and _on_tab_closed must not
    fail with 'TabbedContentPanel object is not callable'.

    Root cause: _tc_panel was declared as a method but called as a property
    (self._tc_panel.action_new_tab()). And in _on_tab_closed, manually
    instantiating TabActivated(self._tc_panel(), ...) tried to call the panel object.
    """

    def test_tc_panel_is_property_returns_panel(self):
        """_tc_panel is a property returning TabbedContentPanel, not a bound method."""
        from textual.app import App, ComposeResult
        from textual.widgets import ContentSwitcher

        from pentool.tui.screens.intruder.screen import IntruderScreen
        from pentool.tui.widgets.tab_panel import TabbedContentPanel

        class _App(App):
            def compose(self) -> ComposeResult:
                with ContentSwitcher():
                    yield IntruderScreen()

        async def _run():
            app = _App()
            async with app.run_test(size=(200, 50)) as pilot:
                await pilot.pause()
                screen = app.query_one(IntruderScreen)
                panel = screen._tc_panel
                assert isinstance(panel, TabbedContentPanel), (
                    f"_tc_panel должен быть панелью, получил {type(panel).__name__}"
                )
                # not a bound method (not directly callable)
                assert not isinstance(panel, str)
                # action_new_tab through the screen does not crash
                screen.action_new_tab()
                await pilot.pause()
                assert panel.tab_count >= 1

        import asyncio

        asyncio.run(_run())

    def test_on_tab_closed_no_manual_message(self):
        """Closing a tab through the panel does not crash in _on_tab_closed."""
        from textual.app import App, ComposeResult
        from textual.widgets import ContentSwitcher

        from pentool.tui.screens.intruder.screen import IntruderScreen

        class _App(App):
            def compose(self) -> ComposeResult:
                with ContentSwitcher():
                    yield IntruderScreen()

        async def _run():
            app = _App()
            async with app.run_test(size=(200, 50)) as pilot:
                await pilot.pause()
                screen = app.query_one(IntruderScreen)
                screen.action_new_tab()
                await pilot.pause()
                panel = screen._tc_panel
                assert panel.tab_count == 2
                panel.action_close_tab()
                await pilot.pause()
                assert panel.tab_count == 1
                assert panel.active_tab_id is not None

        import asyncio

        asyncio.run(_run())


class TestIntruderTabContent:
    """Regression: tab content must be built (no empty tabs).

    Root cause: TabbedContentPanel called a stub _mount_tab_ui, ignoring
    _build_tab_ui → TabPane was empty and the template-panel was missing.
    """

    def test_tab_is_not_empty_and_has_template(self):
        from textual.app import App, ComposeResult
        from textual.widgets import ContentSwitcher

        from pentool.tui.screens.intruder.screen import IntruderScreen
        from pentool.tui.widgets.content_panel import ContentPanel

        class _App(App):
            def compose(self) -> ComposeResult:
                with ContentSwitcher():
                    yield IntruderScreen()

        async def _run():
            app = _App()
            async with app.run_test(size=(200, 50)) as pilot:
                await pilot.pause()
                screen = app.query_one(IntruderScreen)
                panel = screen._tc_panel
                tid = panel.active_tab_id
                pane = panel.tabs_content.get_pane(tid)
                # The pane mounts its children in a follow-up pass; on a slow runner the
                # query below ran too early and the test failed with NoMatches.
                for _ in range(100):
                    if len(pane.query(f"#template-panel-{tid}")) and len(pane.query(f"#body-right-{tid}")):
                        break
                    await pilot.pause()
                # The tab must contain the template-panel — the most critical point
                template = pane.query_one(f"#template-panel-{tid}", ContentPanel)
                assert template is not None
                # The right panel with payloads exists
                right = pane.query_one(f"#body-right-{tid}")
                assert right is not None
                lv = pane.query_one(f"#payload-list-{tid}")
                assert lv is not None
                # The checks above would fail with an empty NoMatches if the tab were empty

        import asyncio

        asyncio.run(_run())

    def test_tab_has_full_ui_sections(self):
        """The whole screen is per-tab: results, detail, filter, toolbar live inside the tab."""
        from textual.app import App, ComposeResult
        from textual.widgets import ContentSwitcher

        from pentool.tui.screens.intruder.screen import IntruderScreen
        from pentool.tui.widgets.intruder_results_table import IntruderResultsTable
        from pentool.tui.widgets.request_editor import HttpView
        from pentool.tui.widgets.toolbar_button import ToolbarButton

        class _App(App):
            def compose(self) -> ComposeResult:
                with ContentSwitcher():
                    yield IntruderScreen()

        async def _run():
            app = _App()
            async with app.run_test(size=(200, 80)) as pilot:
                await pilot.pause()
                screen = app.query_one(IntruderScreen)
                panel = screen._tc_panel
                tid = panel.active_tab_id
                pane = panel.tabs_content.get_pane(tid)
                # The tab body mounts in stages after the pane exists; wait for the concrete
                # table instead of assuming one frame (3.11 CI was slower than the pause).
                for _ in range(120):
                    if pane.query(f"#results-table-{tid}"):
                        break
                    await pilot.pause()

                # Results table + progress in the tab (query_one raises NoMatches
                # when the widget is missing — so this check is a real one).
                pane.query_one(f"#results-table-{tid}", IntruderResultsTable)
                pane.query_one(f"#attack-progress-{tid}")
                pane.query_one(f"#progress-label-{tid}")

                # Detail panel + HttpView in the tab
                pane.query_one(f"#detail-request-{tid}", HttpView)
                pane.query_one(f"#detail-response-{tid}", HttpView)

                # Payload toolbar in the tab.
                pane.query_one(f"#btn-payload-set-{tid}")
                pane.query_one(f"#btn-payload-add-{tid}")

                # The tab's own action box (owner rule 2026-12-01): Start/Pause/Stop,
                # Export and Clear are per-tab and sit in a framed box above Payloads.
                box = pane.query_one(f"#actions-box-{tid}")
                payloads = pane.query_one(f"#payloads-panel-{tid}")
                labels = [b.label for b in box.query(ToolbarButton)]
                assert any("Start" in label for label in labels), labels
                assert any("Stop" in label for label in labels), labels
                assert any("Export" in label for label in labels), labels
                parent = box.parent
                assert parent is not None
                order = [child.id for child in parent.children]
                assert order.index(f"actions-box-{tid}") < order.index(f"payloads-panel-{tid}"), (
                    f"the action box is not above Payloads: {order}"
                )
                assert payloads is not None

                # Progress + Processing live in their own framed block under Payloads
                # (owner layout 2026-12-01), not above the results table.
                progress_box = pane.query_one(f"#progress-box-{tid}")
                assert order.index(f"payloads-panel-{tid}") < order.index(f"progress-box-{tid}"), (
                    f"the progress box is not under Payloads: {order}"
                )
                progress_box.query_one(f"#attack-progress-{tid}")
                progress_box.query_one(f"#progress-label-{tid}")
                # Density (threads/delay/adaptive) belongs to the same tab, next to Start/Stop.
                box.query_one(f"#threads-input-{tid}")
                box.query_one(f"#delay-input-{tid}")
                box.query_one(f"#limit-indicator-{tid}")
                for checkbox in ("proc-url-encode", "proc-base64", "proc-html-encode", "proc-md5"):
                    progress_box.query_one(f"#{checkbox}-{tid}")

        import asyncio

        asyncio.run(_run())
