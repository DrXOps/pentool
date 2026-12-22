"""Integration tests: new features — Sequencer, Target, Decoder, Dashboard Live, Settings Network.

Checks widget presence and basic behavior without crashes.
"""

from __future__ import annotations

import pytest

from pentool.core.config import Config, set_config


@pytest.fixture(autouse=True)
def isolated_config(tmp_path):
    """Isolated configuration for each test."""
    cfg = Config(
        db_path=str(tmp_path / "test.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19095,
    )
    set_config(cfg)
    return cfg


# ── Sequencer ─────────────────────────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestSequencerScreen:
    @pytest.mark.asyncio
    @pytest.mark.usefixtures("patch_tui_io")
    async def test_sequencer_in_dom(self) -> None:
        """Sequencer screen mounts without errors."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.sequencer.screen import SequencerScreen

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("Q")
            await pilot.pause()
            screens = app.query(SequencerScreen)
            assert len(screens) > 0

    @pytest.mark.asyncio
    async def test_seq_token_area_in_dom(self) -> None:
        """TextArea for token input is present in DOM."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("Q")
            await pilot.pause()
            ta = app.query("#seq-token-area")
            assert len(ta) > 0

    @pytest.mark.asyncio
    async def test_seq_actions_live_only_in_the_module_header(self) -> None:
        """Analyze/Load/Clear/Copy/Export are header actions — and appear once.

        The screen used to draw its own Toolbar with the same five buttons while the
        module header offered them too, so the user saw the row twice (the same defect
        was fixed in Scanner earlier).
        """
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.sequencer.screen import SequencerScreen
        from pentool.tui.widgets.toolbar import Toolbar

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("Q")
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            offered = {action.action for action in screen.header_spec().actions}
            assert {"analyze", "load", "clear", "copy", "export"} <= offered
            assert not screen.query(Toolbar), "the action row is drawn twice"

    @pytest.mark.asyncio
    async def test_seq_analyze_no_tokens_shows_warning(self) -> None:
        """Analyze without tokens warns the user and leaves the sequencer empty."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.sequencer.screen import SequencerScreen

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("Q")
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            notes: list[tuple[str, str]] = []
            original_notify = screen.notify_user

            def _capture(message, *args, **kwargs):
                notes.append((str(message), kwargs.get("severity", "information")))
                return original_notify(message, *args, **kwargs)

            screen.notify_user = _capture  # type: ignore[method-assign]
            # The header dispatches to `header_action("analyze")`; the action itself is
            # the same method, so calling it is what a header press ends up doing.
            screen.action_analyze()
            await pilot.pause()
            assert app._exception is None
            assert ("No tokens to analyze", "warning") in notes, f"expected a no-tokens warning; got {notes}"
            assert screen._seq.count == 0


# ── Target ────────────────────────────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestTargetScreen:
    @staticmethod
    async def _open_target(pilot):
        """Open Target with the `T` hotkey and wait for the lazy screen to mount."""
        from pentool.tui.screens.target.screen import TargetScreen

        await pilot.pause()
        await pilot.press("T")
        for _ in range(80):
            await pilot.pause()
            if pilot.app.query(TargetScreen):
                return pilot.app.query_one(TargetScreen)
        raise AssertionError("TargetScreen did not mount after the T hotkey")

    @pytest.mark.asyncio
    async def test_target_in_dom(self) -> None:
        """Target screen mounts on the `T` hotkey."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.target.screen import TargetScreen

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 35)) as pilot:
            await self._open_target(pilot)
            screens = app.query(TargetScreen)
            assert len(screens) > 0, "TargetScreen did not mount"

    @pytest.mark.asyncio
    async def test_scope_rules_button_in_dom(self) -> None:
        """The Scope action is a module-header button (`header_spec()` actions).

        Target's scope controls (Add/Remove/Scope/Crawl) moved from an in-screen
        button row into the module header's action strip (see
        `TargetScreen.header_spec`), drawn into `#hdr-act-N` slots. The old id
        `#btn-scope-rules` no longer exists.
        """
        from pentool.tui.app import PentoolApp
        from pentool.tui.widgets.toolbar_button import ToolbarButton

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await self._open_target(pilot)
            actions = [
                b.data_action
                for b in app.query(".hdr-act")
                if isinstance(b, ToolbarButton) and b.display and b.data_action
            ]
            assert "scope_rules" in actions, f"the Scope header action is missing; header shows {actions}"

    @pytest.mark.asyncio
    async def test_site_tree_in_dom(self) -> None:
        """The Site Map tree is mounted when Target opens."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 35)) as pilot:
            await self._open_target(pilot)
            tree = app.query("#site-tree")
            assert len(tree) > 0, "the Site Map tree is missing"


# ── Decoder ───────────────────────────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestDecoderScreen:
    @pytest.mark.asyncio
    async def test_decoder_in_dom(self) -> None:
        """Decoder screen mounts."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.decoder.screen import DecoderScreen

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("D")
            await pilot.pause()
            screens = app.query(DecoderScreen)
            assert len(screens) > 0


# ── Dashboard Live Tab ────────────────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestDashboardLiveTab:
    @pytest.mark.asyncio
    async def test_dashboard_in_dom(self) -> None:
        """Dashboard screen mounts without errors."""
        from pentool.tui.app import PentoolApp
        from pentool.tui.screens.dashboard.screen import DashboardScreen

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("H")
            await pilot.pause()
            screens = app.query(DashboardScreen)
            assert len(screens) > 0

    @pytest.mark.asyncio
    async def test_live_feed_in_dom(self) -> None:
        """Dashboard live feed log is present."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("H")
            await pilot.pause()
            feed = app.query("#feed-log")
            assert len(feed) > 0


# ── Settings Network Tab ──────────────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestSettingsNetworkTab:
    @pytest.mark.asyncio
    async def test_settings_network_tab_in_dom(self) -> None:
        """Network tab is present in Settings (Block 4.10)."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+comma")  # open Settings
            await pilot.pause()
            network_tab = app.query("#tab-network")
            assert len(network_tab) > 0

    @pytest.mark.asyncio
    async def test_settings_user_agent_input_in_dom(self) -> None:
        """User-Agent input is present in DOM."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+comma")
            await pilot.pause()
            inp = app.query("#set-user-agent")
            assert len(inp) > 0

    @pytest.mark.asyncio
    async def test_settings_collaborator_url_input_in_dom(self) -> None:
        """Collaborator URL input is present in DOM."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("ctrl+comma")
            await pilot.pause()
            inp = app.query("#set-collaborator-url")
            assert len(inp) > 0


# ── Grep Match/Extract (Intruder Block 4.4) ────────────────────────────────────


@pytest.mark.integration
@pytest.mark.usefixtures("patch_tui_io")
class TestIntruderGrepBar:
    @staticmethod
    async def _open_intruder(pilot):
        """Open Intruder and return (screen, active tab id) once the body is mounted.

        Module screens are lazy and the Intruder tab body mounts asynchronously a few
        frames after the `I` keypress, so every widget below has a per-tab id
        (`#intruder-filter-bar-<tab_id>`).
        """
        from pentool.tui.screens.intruder.screen import IntruderScreen

        await pilot.pause()
        await pilot.press("I")
        for _ in range(80):
            await pilot.pause()
            hits = pilot.app.query(IntruderScreen)
            if hits and hits.first()._active_tab is not None:
                screen = hits.first()
                tab_id = screen._active_tab.tab_id
                if screen.query(f"#intruder-filter-bar-{tab_id}"):
                    return screen, tab_id
        raise AssertionError("Intruder tab body did not mount")

    @pytest.mark.asyncio
    async def test_grep_bar_in_dom(self) -> None:
        """The filter bar with Status/Length/Grep/Extract is mounted in the tab."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            _, tab_id = await self._open_intruder(pilot)
            bar = app.query(f"#intruder-filter-bar-{tab_id}")
            assert len(bar) > 0, "the Intruder filter bar is missing"

    @pytest.mark.asyncio
    async def test_grep_match_input_in_dom(self) -> None:
        """Grep Match input is present in DOM."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await self._open_intruder(pilot)
            inp = app.query("#grep-match-input")
            assert len(inp) > 0, "the Grep Match input is missing"

    @pytest.mark.asyncio
    async def test_grep_apply_button_in_dom(self) -> None:
        """Filter Apply button is present in DOM."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await self._open_intruder(pilot)
            btn = app.query("#btn-filter-apply")
            assert len(btn) > 0, "the filter Apply button is missing"

    @pytest.mark.asyncio
    async def test_grep_apply_no_crash(self) -> None:
        """Apply with empty pattern — no crash."""
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(140, 40)) as pilot:
            await self._open_intruder(pilot)
            await pilot.click("#btn-filter-apply")
            await pilot.pause()
            assert app._exception is None
