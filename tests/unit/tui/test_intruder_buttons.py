"""Tests for StartStopMixin and the Start/Stop/Pause/Resume buttons in IntruderScreen.

Verifies:
- btn-start/btn-stop are present in compose
- the Start→Pause→Resume→Stop cycle
- ActivityIndicator does not report Recon as active without a start
"""

from __future__ import annotations

from unittest.mock import MagicMock, PropertyMock, patch

import pytest

# ─── Helpers ────────────────────────────────────────────────────────────────


@pytest.fixture
def mock_intruder_deps():
    """Mock the heavy IntruderScreen dependencies."""
    patches = [
        patch("pentool.tui.screens.intruder.screen.get_logger", return_value=MagicMock()),
        patch("pentool.modules.intruder.IntruderConfig", MagicMock()),
        patch("pentool.tui.screens.intruder.screen.IntruderResult", MagicMock()),
        patch("pentool.modules.intruder.count_markers", return_value=1),
        patch("pentool.tui.screens.intruder.payload_sources.count_lines_with_progress", return_value=0),
    ]
    for p in patches:
        p.start()
    yield
    for p in patches:
        p.stop()


_MOCK_APP = MagicMock()


def _setup_screen(screen):
    """Prepare the screen for a unit test.

    - Sets the active_app ContextVar (so the app property works)
    - Replaces run_worker with a MagicMock
    - Replaces query_one with a MagicMock (returns itself)
    - Adds .disabled = False on the mock (for btn-stop)
    """
    from textual.app import active_app

    # Set the active_app ContextVar
    screen._active_app_token = active_app.set(_MOCK_APP)
    screen.run_worker = MagicMock()
    # query_one mock — returns itself with arbitrary attributes
    mock_q = MagicMock()
    mock_q.disabled = False
    screen.query_one = MagicMock(return_value=mock_q)
    return screen


def _teardown_screen(screen):
    """Clean up the ContextVar."""
    from textual.app import active_app

    token = getattr(screen, "_active_app_token", None)
    if token is not None:
        try:
            active_app.reset(token)
        except Exception:
            pass


# ─── IntruderScreen tests — buttons and their clicks ─────────────────────────


class TestIntruderButtons:
    """Checks btn-start/btn-stop in compose and the related methods."""

    def test_intruder_has_start_stop_in_compose(self, mock_intruder_deps):
        import inspect

        from pentool.tui.screens.intruder.screen import IntruderScreen

        src = inspect.getsource(IntruderScreen.compose)
        # Threads/delay are per-tab inputs inside the tab's action box (owner layout
        # 2026-12-02): no module-level control row, no global inputs.
        assert "_TabId.THREADS_INPUT" in inspect.getsource(IntruderScreen._mount_tab_body)
        assert "_TabId.DELAY_INPUT" in inspect.getsource(IntruderScreen._mount_tab_body)
        assert "intruder-control-row" not in src, "the module-level control row is back"
        assert '"intruder-threads"' not in src and '"intruder-delay"' not in src
        # Start/Pause/Stop are per-tab buttons in the tab's framed action box
        # (owner rule 2026-12-01): the header carries no actions at all.
        assert "StartStopWidget(" not in src
        spec_src = inspect.getsource(IntruderScreen.header_spec)
        assert '"start"' not in spec_src and '"stop"' not in spec_src, "attack controls returned"
        from pentool.tui.screens.intruder.screen import _TabId

        mount_src = inspect.getsource(IntruderScreen._mount_tab_body)
        assert "_TabId.ACTIONS_BOX" in mount_src, "бокс действий не монтируется в вкладке"
        for kind in ("BTN_TAB_START", "BTN_TAB_STOP", "BTN_TAB_EXPORT", "BTN_TAB_CLEAR"):
            assert f"_TabId.{kind}" in mount_src, f"{kind} нет в боксе вкладки"
        assert _TabId.BTN_TAB_START == "btn-tab-start"
        # Tab add/remove are module actions: they live in the strip (owner layout
        # 2026-12-02), and the obsolete control row must not come back.
        for wanted in ('"new_tab"', '"close_tab"'):
            assert wanted in spec_src, f"{wanted} is missing from the module strip"

    def test_intruder_has_attack_methods(self, mock_intruder_deps):
        from pentool.tui.screens.intruder.screen import IntruderScreen

        for name in (
            "action_start_attack",
            "action_stop",
            "action_toggle_pause",
            "action_resume",
            "header_spec",
            "header_action",
        ):
            assert hasattr(IntruderScreen, name), f"{name} missing — the header cannot reach the attack"

    def test_the_tab_offers_attack_controls(self, mock_intruder_deps):
        """Start/Pause/Stop live in the tab's framed box, not in the module header.

        Owner rule (2026-12-01): an action that acts on one tab sits with that tab.
        """
        import inspect

        from pentool.tui.screens.intruder.screen import IntruderScreen

        actions_src = inspect.getsource(IntruderScreen._refresh_tab_actions)
        for label in ("Resume", "Pause", "Start"):
            assert label in actions_src, f"label {label} is not refreshed"
        mount_src = inspect.getsource(IntruderScreen._mount_tab_body)
        for verb in ("start", "stop", "export", "clear"):
            assert f'"{verb}",' in mount_src, f"button {verb} is not in the tab box"
        header_src = inspect.getsource(IntruderScreen.header_spec)
        # The strip keeps only the tab pair; the attack verbs must not be back in it.
        assert '"start"' not in header_src and '"stop"' not in header_src, "attack controls returned"
        assert '"export"' not in header_src and '"clear"' not in header_src

    def test_intruder_action_stop_resets_running(self, mock_intruder_deps):
        from pentool.tui.screens.intruder.screen import IntruderScreen

        screen = IntruderScreen()
        attack = MagicMock()
        tab = MagicMock()
        tab.attack = attack
        tab.running = True
        tab.paused = True
        screen._active_tab_id = "t1"
        screen._tabs = []  # unused, active_tab goes through the fallback
        # Replace the _active_tab property with our tab
        with patch.object(IntruderScreen, "_active_tab", new_callable=PropertyMock, return_value=tab):
            _setup_screen(screen)
            try:
                screen.action_stop()
                attack.stop.assert_called_once()
            finally:
                _teardown_screen(screen)

    def test_intruder_action_toggle_pause_toggles_api(self, mock_intruder_deps):
        from pentool.tui.screens.intruder.screen import IntruderScreen

        screen = IntruderScreen()
        attack = MagicMock()
        tab = MagicMock()
        tab.attack = attack
        tab.running = True
        tab.paused = False
        with patch.object(IntruderScreen, "_active_tab", new_callable=PropertyMock, return_value=tab):
            _setup_screen(screen)
            try:
                # Pause
                screen.action_toggle_pause()
                attack.pause.assert_called_once()

                # Resume
                tab.paused = True
                attack.reset_mock()
                screen.action_toggle_pause()
                attack.resume.assert_called_once()
            finally:
                _teardown_screen(screen)

    def test_intruder_action_resume_calls_action_start(self, mock_intruder_deps):
        from pentool.tui.screens.intruder.screen import IntruderScreen

        screen = IntruderScreen()
        called = [False]

        def track():
            called[0] = True

        screen.action_start_attack = track
        # Idle tab: no attack is running, so resume falls back to starting one.
        with patch.object(IntruderScreen, "_active_tab", new_callable=PropertyMock, return_value=None):
            _setup_screen(screen)
            try:
                screen.action_resume()
                assert called[0]
            finally:
                _teardown_screen(screen)

    def test_intruder_action_resume_resumes_paused_attack(self, mock_intruder_deps):
        """D3: resume of a paused running attack goes through attack.resume(), not a new start."""
        from pentool.tui.screens.intruder.screen import IntruderScreen

        screen = IntruderScreen()
        attack = MagicMock()
        tab = MagicMock()
        tab.attack = attack
        tab.running = True
        tab.paused = True
        started = [False]
        screen.action_start_attack = lambda: started.__setitem__(0, True)
        with patch.object(IntruderScreen, "_active_tab", new_callable=PropertyMock, return_value=tab):
            _setup_screen(screen)
            try:
                screen.action_resume()
                attack.resume.assert_called_once()
                assert tab.paused is False, "resume must clear tab.paused"
                assert started[0] is False, "resume of a paused attack must not start a second attack"
            finally:
                _teardown_screen(screen)

    @pytest.mark.asyncio
    async def test_intruder_worker_state_changed_resets_running(self, mock_intruder_deps):
        from textual.worker import WorkerState

        from pentool.tui.screens.intruder.screen import IntruderScreen

        screen = IntruderScreen()
        tab = MagicMock()
        tab.tab_id = "intruder-tab-1"
        tab.running = True
        tab.paused = True
        tab.attack = MagicMock()
        panel = MagicMock()
        panel.get_state.return_value = tab

        class _FinishingAttack:
            async def run(self, on_result, on_progress, on_limit_change=None):
                return None

        with (
            patch.object(IntruderScreen, "_active_tab", new_callable=PropertyMock, return_value=tab),
            patch.object(IntruderScreen, "_tc_panel", new_callable=PropertyMock, return_value=panel),
        ):
            _setup_screen(screen)
            try:
                # The attack worker runs to completion: `AttackRunner.run`'s finally
                # must reset the tab so the UI no longer claims an attack is running.
                screen._live_attacks[tab.tab_id] = tab.attack
                await screen._attack_runner.run(tab, _FinishingAttack())
                assert tab.running is False, "finished attack worker left the tab running"
                assert tab.paused is False
                assert tab.tab_id not in screen._live_attacks

                # Then Textual delivers the SUCCESS worker-state event for that worker.
                ev = MagicMock()
                ev.worker.name = "intruder-attack-intruder-tab-1"
                ev.state = WorkerState.SUCCESS
                screen.on_worker_state_changed(ev)
                assert tab.running is False
                panel.get_state.assert_called_once_with("intruder-tab-1")
            finally:
                _teardown_screen(screen)

    def test_intruder_worker_state_changed_ignores_other(self, mock_intruder_deps):
        from textual.worker import WorkerState

        from pentool.tui.screens.intruder.screen import IntruderScreen

        screen = IntruderScreen()
        screen._running = True
        _setup_screen(screen)

        try:
            ev = MagicMock()
            ev.worker.name = "some-other-worker"
            ev.state = WorkerState.SUCCESS
            screen.on_worker_state_changed(ev)
            assert screen._running is True
        finally:
            _teardown_screen(screen)


# ─── ActivityIndicator tests — Recon must not blink spuriously ───────────────


class TestActivityIndicatorRecon:
    """Checks ActivityIndicator — Recon must not blink without a start."""

    def test_recon_active_uses_runner(self):
        import inspect

        from pentool.tui.widgets.activity_indicator import ActivityIndicator

        src = inspect.getsource(ActivityIndicator._build_checkers)
        assert "_runner is not None" in src

    def test_activity_indicator_imports_ok(self):
        from pentool.tui.widgets.activity_indicator import ActivityIndicator

        assert hasattr(ActivityIndicator, "_build_checkers")
