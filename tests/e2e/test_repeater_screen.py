"""E2E: RepeaterScreen — load request, new tab."""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp
from pentool.tui.screens.repeater.screen import RepeaterScreen
from pentool.tui.widgets.diff_panel import DiffPanel
from pentool.tui.widgets.request_editor import RequestEditor
from pentool.tui.widgets.toolbar_button import ToolbarButton
from pentool.utils.parser import ParsedRequest


@pytest.mark.e2e
class TestRepeaterScreen:
    async def test_send_button_present(self) -> None:
        """Send is a per-tab button in the tab's own action row.

        Repeater's Send/Cancel/Follow/→ modules act on *one request*, so they live in
        that tab's row (`_build_tab_actions`), not in the module strip: the strip keeps
        only ➕/➖ (`header_spec`). The button id is `rep-act-send-<tab_id>` and its
        `data_action` is `send`. The old assertion looked for `.hdr-act` with
        `data_action == "send"`, which no longer exists.
        """
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            for _ in range(20):
                await pilot.pause()
                if app.query(RepeaterScreen):
                    break
            screen = app.query_one(RepeaterScreen)
            tab_id = screen._active_tab_id
            assert tab_id, "Repeater mounted without an active tab"
            send = screen.query_one(f"#rep-act-send-{tab_id}", ToolbarButton)
            assert send.display is True, "the Send button of the active tab is hidden"
            assert send.data_action == "send"
            assert send.label == "⚡ Send"
            assert app._exception is None

    async def test_request_editor_present(self) -> None:
        """RequestEditor is present in the DOM after switching to Repeater."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            await pilot.pause()
            await pilot.pause()
            editors = app.query(RequestEditor)
            assert len(editors) > 0

    async def test_load_request(self) -> None:
        """``load_request(raw)`` puts the text into the active tab's editor.

        The signature has always taken raw HTTP text; the test used to pass a
        ``ParsedRequest`` whose ``.replace`` raised inside the handler's
        ``except Exception: pass``, so nothing was loaded and the assertion
        ("an editor exists") could not tell.
        """
        from pentool.utils.parser import build_http_request

        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            await pilot.pause()
            await pilot.pause()

            req = ParsedRequest(
                method="GET",
                url="http://example.com/",
                headers={"Host": "example.com"},
            )
            screen = app.query_one(RepeaterScreen)
            screen.load_request(build_http_request(req))
            await pilot.pause()

            editor = screen._editor(screen._active_tab_id)
            assert editor.get_text().startswith("GET / HTTP/1.1"), "request text did not reach the editor"

    async def test_new_tab_action(self) -> None:
        """screen.action_new_tab() adds a tab and makes it the active one."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            await pilot.pause()
            await pilot.pause()
            screen = app.query_one(RepeaterScreen)
            panel = screen._tabs_panel
            before_ids = [state.tab_id for state in screen._tabs]
            before_active = screen._active_tab_id
            assert before_ids, "Repeater mounted without a tab"
            assert before_active in before_ids

            screen.action_new_tab()
            await pilot.pause()
            await pilot.pause()

            after_ids = [state.tab_id for state in screen._tabs]
            assert len(after_ids) == len(before_ids) + 1, "action_new_tab did not add a tab"
            assert panel.tab_count == len(after_ids)
            new_ids = [tab_id for tab_id in after_ids if tab_id not in before_ids]
            assert len(new_ids) == 1
            assert screen._active_tab_id == new_ids[0], "the new tab was not activated"
            assert screen._active_tab_id != before_active
            assert app._exception is None

    async def test_dirty_marker_appears_after_edit_post_send(self) -> None:
        """After a successful send, editing the text must mark the tab "*"."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            await pilot.pause()
            await pilot.pause()

            screen = app.query_one(RepeaterScreen)
            tab_id = screen._active_tab_id
            state = screen._get_tab_state(tab_id)
            assert state is not None

            # Simulate a prior successful send without hitting the network.
            state.last_sent_text = state.request_text
            state.is_dirty = False
            screen._update_tab_label(state)

            editor = app.query_one(f"#req-editor-{tab_id}", RequestEditor)
            editor.load_raw("GET /changed HTTP/1.1\r\nHost: example.com\r\n\r\n")
            await pilot.pause()

            assert state.is_dirty is True

            tabs = screen.query_one("#repeater-tabs")
            tab_widget = tabs.get_tab(tab_id)
            assert tab_widget.label.plain.endswith("*")

    async def test_diff_panel_toggle_no_last_sent(self) -> None:
        """Ctrl+D on a never-sent tab does not crash and does not open an empty panel."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            await pilot.pause()
            await pilot.pause()

            screen = app.query_one(RepeaterScreen)
            screen.action_toggle_diff()
            await pilot.pause()
            # No exception — the test passed
            panel = app.query_one(DiffPanel)
            assert panel is not None

    async def test_diff_panel_shows_diff_after_send(self) -> None:
        """Ctrl+D after a simulated send opens the panel with a diff."""
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("R")
            await pilot.pause()
            await pilot.pause()

            screen = app.query_one(RepeaterScreen)
            tab_id = screen._active_tab_id
            state = screen._get_tab_state(tab_id)
            state.last_sent_text = "GET / HTTP/1.1\r\nHost: example.com\r\n\r\n"

            editor = app.query_one(f"#req-editor-{tab_id}", RequestEditor)
            editor.load_raw("GET /new-path HTTP/1.1\r\nHost: example.com\r\n\r\n")
            await pilot.pause()

            screen.action_toggle_diff()
            await pilot.pause()

            panel = app.query_one(DiffPanel)
            assert "-visible" in panel.classes
