"""E2E scenarios S4/S6/M3: Repeater tabs, per-tab responses and Comparer hand-off.

The HTTP transport boundary (`RepeaterService.send_request`) is mocked with an
offline 200 responder; everything else — tabs, editors, response panels, the
Comparer screen and the SQLite tab registry — is the real product code.
"""

from __future__ import annotations

import pytest
from textual.widgets import ContentSwitcher, TabbedContent

from pentool.services.repeater_service import RepeaterService
from pentool.storage.base_sqlite_storage import BaseSqliteStorage
from pentool.tui.app import PentoolApp
from pentool.tui.screens.comparer.screen import ComparerScreen
from pentool.tui.screens.repeater.screen import RepeaterScreen
from pentool.utils.parser import ParsedResponse


def _raw(path: str) -> str:
    return f"GET {path} HTTP/1.1\r\nHost: target.test\r\n\r\n"


def _fake_http_server(calls: dict[str, int]):
    """Offline transport: 200 OK whose body names the path and call number."""

    async def _send(self, raw_request, tab_name="Tab", follow_redirects=True):
        path = raw_request.split(" ", 2)[1] if " " in raw_request else "?"
        calls[path] = calls.get(path, 0) + 1
        body = f"response-{calls[path]} for {path}"
        resp = ParsedResponse(status=200, headers={"Content-Type": "text/plain"}, body=body)
        return resp, 7, None

    return _send


async def _settle(pilot, frames: int = 120, until=None) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause()


async def _wait_editor(screen: RepeaterScreen, pilot, expected: str, tab_id: str | None = None) -> str:
    text = ""
    for _ in range(200):
        await pilot.pause()
        try:
            text = screen._editor(tab_id).get_text()
        except Exception:  # noqa: BLE001 - the editor body mounts a frame later
            text = ""
        if expected in text:
            return text
    return text


async def _open_repeater(pilot) -> RepeaterScreen:
    app = pilot.app
    app._skip_project_guard = True
    await pilot.pause()
    await pilot.press("R")
    screen = None
    for _ in range(150):
        await pilot.pause()
        hits = app.query(RepeaterScreen)
        if hits:
            screen = hits.first()
            break
    assert screen is not None, "RepeaterScreen did not mount after the R hotkey"
    text = await _wait_editor(screen, pilot, "GET / HTTP/1.1")
    assert "GET / HTTP/1.1" in text, f"the first tab did not load its request: {text!r}"
    return screen


def _header_button(app, action: str):
    for button in app.query(".hdr-state, .hdr-act"):
        if getattr(button, "data_action", "") == action and button.display:
            return button
    raise AssertionError(f"no visible header button for action {action!r}")


async def _click_new_tab(app, pilot, screen: RepeaterScreen, expected_count: int) -> str:
    before_ids = [t.tab_id for t in screen._tabs]
    await pilot.click(_header_button(app, "new_tab"))
    await _settle(pilot, 150, until=lambda: len(screen._tabs) == expected_count and screen._active_tab_id is not None)
    assert len(screen._tabs) == expected_count, f"new tab was not created (have {len(screen._tabs)})"
    new_id = screen._active_tab_id
    assert new_id and new_id not in before_ids, "the new tab was not activated"
    # Wait until the freshly created tab's editor is composed and filled.
    for _ in range(150):
        await pilot.pause()
        try:
            if screen._editor(new_id).get_text():
                break
        except Exception:  # noqa: BLE001
            pass
    assert screen._get_tab_state(new_id) is not None
    return new_id


async def _click_tab(app, pilot, screen: RepeaterScreen, tab_id: str) -> None:
    tabs = app.query_one("#repeater-tabs", TabbedContent)
    await pilot.click(tabs.get_tab(tab_id))
    await _settle(pilot, 120, until=lambda: screen._active_tab_id == tab_id and tabs.active == tab_id)
    assert screen._active_tab_id == tab_id, f"clicking tab {tab_id} did not activate it (active={screen._active_tab_id})"


async def _send_tab(app, pilot, screen: RepeaterScreen, tab_id: str) -> None:
    send = screen.query_one(f"#rep-act-send-{tab_id}")
    await pilot.click(send)
    await _settle(pilot, 200, until=lambda: not screen._sending and "response-" in screen._viewer(tab_id).get_text())
    assert not screen._sending, "Send worker did not finish"
    assert "200" in screen._viewer(tab_id).get_text(), (
        f"the response panel does not show HTTP 200: {screen._viewer(tab_id).get_text()!r}"
    )


async def _three_tabs_with_requests(app, pilot, monkeypatch) -> tuple[RepeaterScreen, list[str], dict[str, int]]:
    calls: dict[str, int] = {}
    monkeypatch.setattr(RepeaterService, "send_request", _fake_http_server(calls))
    screen = await _open_repeater(pilot)
    tab1 = screen._active_tab_id
    assert tab1
    screen._editor(tab1).load_raw(_raw("/a"))
    await _wait_editor(screen, pilot, "GET /a", tab1)

    tab2 = await _click_new_tab(app, pilot, screen, 2)
    screen._editor(tab2).load_raw(_raw("/b"))
    await _wait_editor(screen, pilot, "GET /b", tab2)

    tab3 = await _click_new_tab(app, pilot, screen, 3)
    screen._editor(tab3).load_raw(_raw("/c"))
    await _wait_editor(screen, pilot, "GET /c", tab3)

    # Wait for the tab text to be read back into state (deactivation fires on tab switch).
    await _click_tab(app, pilot, screen, tab1)
    await _settle(pilot, 80, until=lambda: screen._get_tab_state(tab3).request_text.startswith("GET /c"))
    return screen, [tab1, tab2, tab3], calls


@pytest.mark.e2e
class TestRepeaterTabsScenario:
    async def test_three_tabs_keep_own_request_and_response(self, monkeypatch) -> None:
        """S4: tabs /a /b /c each Send → 3 responses 200, each tab keeps its own data."""
        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            screen, tab_ids, calls = await _three_tabs_with_requests(app, pilot, monkeypatch)
            assert len(tab_ids) == 3
            assert [t.tab_id for t in screen._tabs] == tab_ids

            for tab_id, path in zip(tab_ids, ("/a", "/b", "/c"), strict=True):
                await _click_tab(app, pilot, screen, tab_id)
                assert f"GET {path} HTTP/1.1" in screen._editor(tab_id).get_text()
                await _send_tab(app, pilot, screen, tab_id)
                viewer_text = screen._viewer(tab_id).get_text()
                assert f"for {path}" in viewer_text, f"tab {tab_id} lost its own response: {viewer_text!r}"

            assert calls == {"/a": 1, "/b": 1, "/c": 1}
            # Each tab still holds its own request and response after all sends.
            for tab_id, path in zip(tab_ids, ("/a", "/b", "/c"), strict=True):
                await _click_tab(app, pilot, screen, tab_id)
                assert f"GET {path} HTTP/1.1" in screen._editor(tab_id).get_text()
                assert f"for {path}" in screen._viewer(tab_id).get_text()
            assert len(screen._tabs) == 3, "tabs were duplicated or lost while sending"
            assert app._exception is None

    async def test_comparer_receives_two_responses_and_shows_diff(self, monkeypatch) -> None:
        """S4: → Comparer from two tabs with responses → diff counter > 0."""
        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            screen, tab_ids, _calls = await _three_tabs_with_requests(app, pilot, monkeypatch)
            # Responses for tabs /b and /c.
            for tab_id in (tab_ids[1], tab_ids[2]):
                await _click_tab(app, pilot, screen, tab_id)
                await _send_tab(app, pilot, screen, tab_id)

            for tab_id in (tab_ids[1], tab_ids[2]):
                await _click_tab(app, pilot, screen, tab_id)
                # Switch the search target to the response pane via the real search bar:
                # ctrl+f opens the bar, clicking its Req/Resp label toggles the target.
                from pentool.tui.widgets.search_bar import SearchBar

                await pilot.press("ctrl+f")
                await _settle(pilot, 80, until=lambda: any(b.display for b in screen.query(SearchBar)))
                bars = [b for b in screen.query(SearchBar) if b.display]
                assert bars, "ctrl+f did not open a search bar"
                bar = bars[0]
                if bar._search_target == "request":
                    await pilot.click(bar.query_one("#search-target-toggle"))
                await _settle(pilot, 80, until=lambda: screen._search_target == "response")
                assert screen._search_target == "response", "the search bar toggle did not target Resp"
                await pilot.press("escape")
                await pilot.pause()

                await pilot.click(screen.query_one(f"#rep-act-comparer-{tab_id}"))
                await _settle(
                    pilot,
                    250,
                    until=lambda: app.module_screen("utils") is not None
                    and app.query_one(ContentSwitcher).current == "screen-utils",
                )
                assert app.query_one(ContentSwitcher).current == "screen-utils"
                # Back to Repeater for the next response.
                await pilot.press("R")
                await _settle(pilot, 150, until=lambda: app.query_one(ContentSwitcher).current == "screen-repeater")

            comparer = app.query_one(ComparerScreen)
            left = comparer.query_one("#cmp-left-panel").content_widget.text
            right = comparer.query_one("#cmp-right-panel").content_widget.text
            assert "for /b" in left, f"the first response did not reach Comparer: {left!r}"
            assert "for /c" in right, f"the second response did not reach Comparer: {right!r}"

            # Back to the Utils module (kept mounted while we were on Repeater).
            await pilot.press("U")
            await _settle(
                pilot,
                150,
                until=lambda: app.query_one(ContentSwitcher).current == "screen-utils"
                and comparer.query_one("#tool-act-compare").region.width > 0,
            )
            assert app.query_one(ContentSwitcher).current == "screen-utils"
            compare_btn = comparer.query_one("#tool-act-compare")
            assert compare_btn.region.width > 0, "the Compare button is not laid out (Comparer pane not visible)"
            await pilot.click(compare_btn)
            await _settle(
                pilot,
                120,
                until=lambda: comparer._last_result is not None
                and "Similarity" in str(comparer.query_one("#cmp-stats").render()),
            )
            assert comparer._last_result is not None, "Compare did not run"
            stats = comparer._last_result.stats
            diff_count = stats.added_lines + stats.removed_lines + stats.changed_lines
            assert diff_count > 0, f"the diff counter is zero for two different responses: {stats}"
            stats_text = str(comparer.query_one("#cmp-stats").render())
            assert "added" in stats_text and "Similarity" in stats_text
            assert app._exception is None

    async def test_close_tab_activates_neighbour(self, monkeypatch) -> None:
        """S6: ➖ Tab closes the active tab and activates its neighbour."""
        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            screen, tab_ids, _calls = await _three_tabs_with_requests(app, pilot, monkeypatch)
            tab1, tab2, tab3 = tab_ids

            # Active is tab1 after the helper; switch to the last tab and close it.
            await _click_tab(app, pilot, screen, tab3)
            await pilot.click(_header_button(app, "close_tab"))
            await _settle(pilot, 150, until=lambda: len(screen._tabs) == 2)
            assert len(screen._tabs) == 2, "➖ Tab did not close the active tab"
            assert tab3 not in [t.tab_id for t in screen._tabs]
            assert screen._active_tab_id == tab2, (
                f"closing the last tab did not activate its left neighbour: active={screen._active_tab_id}"
            )
            assert "GET /b HTTP/1.1" in screen._editor(tab2).get_text()

            await pilot.click(_header_button(app, "close_tab"))
            await _settle(pilot, 150, until=lambda: len(screen._tabs) == 1)
            assert len(screen._tabs) == 1
            assert screen._active_tab_id == tab1, "closing tab 2 did not leave tab 1 active"
            assert "GET /a HTTP/1.1" in screen._editor(tab1).get_text()
            assert app._exception is None

    @pytest.mark.xfail(
        strict=True,
        reason="DEFECT-LAST-TAB-MESSAGE: closing the last Repeater tab is a silent no-op; "
        "no 'Cannot close the last tab' notification is emitted (tab_panel.py:583-584)",
    )
    async def test_close_last_tab_notifies_cannot_close(self, monkeypatch) -> None:
        """S6: ➖ Tab on the last tab refuses and says 'Cannot close the last tab'."""
        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            screen = await _open_repeater(pilot)
            last_id = screen._active_tab_id
            assert last_id and len(screen._tabs) == 1
            notifications: list[str] = []
            monkeypatch.setattr(
                screen,
                "notify_user",
                lambda message, **_kw: notifications.append(str(message)),
                raising=False,
            )

            await pilot.click(_header_button(app, "close_tab"))
            await _settle(pilot, 80)
            assert len(screen._tabs) == 1, "the last tab was closed"
            assert screen._active_tab_id == last_id
            assert any("Cannot close the last tab" in note for note in notifications), (
                f"no 'Cannot close the last tab' notification, got {notifications}"
            )
            assert app._exception is None

    async def test_reopening_same_db_restores_tabs(self, monkeypatch) -> None:
        """S6: tabs are persisted to the project DB and restored on a fresh app launch."""

        async def _real_ensure_open(self) -> bool:
            if self._db is not None:
                return True
            if not self._db_path:
                return False
            await self.init_db(self._db_path)
            return True

        monkeypatch.setattr(BaseSqliteStorage, "ensure_open", _real_ensure_open)

        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            screen = await _open_repeater(pilot)
            tab1 = screen._active_tab_id
            screen._editor(tab1).load_raw(_raw("/a"))
            await _wait_editor(screen, pilot, "GET /a", tab1)
            tab2 = await _click_new_tab(app, pilot, screen, 2)
            screen._editor(tab2).load_raw(_raw("/b"))
            await _wait_editor(screen, pilot, "GET /b", tab2)
            tab3 = await _click_new_tab(app, pilot, screen, 3)
            screen._editor(tab3).load_raw(_raw("/c"))
            await _wait_editor(screen, pilot, "GET /c", tab3)

            # Deactivate tab 3 so its text is read back from the editor and saved.
            await _click_tab(app, pilot, screen, tab1)
            api = screen._get_api()
            assert api is not None
            saved: list[dict] = []
            for _ in range(200):
                await pilot.pause()
                saved = await api.get_tabs()
                texts = sorted(row["request_text"] for row in saved)
                if len(saved) == 3 and any("GET /c" in t for t in texts):
                    break
            assert len(saved) == 3, f"tabs did not reach the DB: {saved}"
            assert all(any(path in row["request_text"] for row in saved) for path in ("/a", "/b", "/c"))
            await screen.close_storage()

        # A fresh app on the same project DB restores the three tabs.
        app2 = PentoolApp()
        async with app2.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            app2._skip_project_guard = True
            await pilot.press("R")
            restored = None
            for _ in range(200):
                await pilot.pause()
                hits = app2.query(RepeaterScreen)
                if hits:
                    restored = hits.first()
                    break
            assert restored is not None, "Repeater did not mount on the second launch"
            await _settle(
                pilot,
                250,
                until=lambda: len(restored._tabs) == 3
                and restored._active_tab_id is not None,
            )
            assert len(restored._tabs) == 3, f"tabs were not restored after relaunch: {len(restored._tabs)}"
            restored_texts = []
            for state in restored._tabs:
                text = await _wait_editor(restored, pilot, "GET /", state.tab_id)
                restored_texts.append(text)
            joined = "\n---\n".join(restored_texts)
            for path in ("/a", "/b", "/c"):
                assert f"GET {path} HTTP/1.1" in joined, f"restored tab {path} lost its request: {joined!r}"
            assert app2._exception is None
            await restored.close_storage()

    async def test_click_tab_then_send_shows_200_and_second_send_no_duplicate_tabs(self, monkeypatch) -> None:
        """M3: click tab 1 / tab 3 → editor shows that tab's request; Send shows 200; resend keeps 3 tabs."""
        app = PentoolApp()
        async with app.run_test(size=(160, 44)) as pilot:
            await pilot.pause()
            screen, tab_ids, calls = await _three_tabs_with_requests(app, pilot, monkeypatch)
            tab1, _tab2, tab3 = tab_ids

            await _click_tab(app, pilot, screen, tab1)
            assert "GET /a HTTP/1.1" in screen._editor(tab1).get_text()
            await _click_tab(app, pilot, screen, tab3)
            assert "GET /c HTTP/1.1" in screen._editor(tab3).get_text()

            await _send_tab(app, pilot, screen, tab3)
            viewer_text = screen._viewer(tab3).get_text()
            assert "200" in viewer_text, f"response panel does not show 200: {viewer_text!r}"
            assert "for /c" in viewer_text
            first_body = "response-1 for /c"
            assert first_body in viewer_text, f"first response body missing: {viewer_text!r}"

            await _settle(pilot, 120, until=lambda: not screen._sending)
            await _send_tab(app, pilot, screen, tab3)
            viewer_text = screen._viewer(tab3).get_text()
            assert "response-2 for /c" in viewer_text, f"second Send did not update the response panel: {viewer_text!r}"
            assert calls["/c"] == 2, f"second Send did not reach the transport: {calls}"
            assert len(screen._tabs) == 3, f"a Send duplicated tabs: {[t.tab_id for t in screen._tabs]}"
            assert [t.tab_id for t in screen._tabs] == tab_ids
            assert screen._active_tab_id == tab3
            assert app._exception is None
