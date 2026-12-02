"""Which Repeater tab ends up active — after a remount, and after "Send to Repeater".

Two owner reports, one mechanism:

* **BUG-29.** The tab the user was on did not survive a module switch. Tab rows are
  restored from the database, but "which one was active" is not part of them, so the
  restore activated the last restored tab instead. Sticky in the app only while the lazy
  screen stayed mounted, hence "sometimes it saves".
* **BUG-28.** "Send to Repeater" creates its tab while the DB restore of a just-mounted
  screen is still in flight; the restore then activated the *example* tab and the request
  sat in tab 2 unseen.

The screen now remembers the active tab's uid with the project and has an explicit
"this tab must become active once the restore finishes" slot.
"""

from __future__ import annotations

import pytest

from pentool.tui.screens.repeater.screen import RepeaterScreen


class _Panel:
    """The panel surface the activation logic touches, and nothing else."""

    def __init__(self, tabs: dict[str, str], active: str | None = None) -> None:
        #: tab_id -> tab_uid (only uid matters for the lookup)
        self._tabs = tabs
        self.tab_count = len(tabs)
        self.active = active or next(iter(tabs), None)
        self.switched: list[str] = []

    def get_tab_id_by_uid(self, tab_uid: str) -> str | None:
        for tab_id, uid in self._tabs.items():
            if uid == tab_uid:
                return tab_id
        return None

    def switch_to(self, tab_id: str) -> None:
        self.active = tab_id
        self.switched.append(tab_id)


def _screen(panel: _Panel) -> RepeaterScreen:
    screen = object.__new__(RepeaterScreen)
    screen._tearing_down = False
    screen._tabs_panel = panel  # type: ignore[assignment]
    screen._pending_active_tab = None
    return screen


def test_the_sent_request_wins_over_the_restored_tab() -> None:
    """BUG-28: the tab a request was sent to becomes active, not the example tab."""
    panel = _Panel({"tab-1": "uid-1", "tab-2": "uid-2"}, active="tab-1")
    screen = _screen(panel)

    screen._pending_active_tab = "tab-2"
    screen._apply_pending_active_tab(saved_uid="uid-1")

    assert panel.active == "tab-2", "активна восстановленная вкладка, а не та, куда ушёл запрос"
    assert screen._pending_active_tab is None, "pending не сброшен — следующая активация вернёт чужую вкладку"


def test_the_saved_tab_is_restored_when_nothing_is_pending() -> None:
    """BUG-29: after a remount the user is back on the tab they left."""
    panel = _Panel({"tab-1": "uid-1", "tab-2": "uid-2", "tab-3": "uid-3"}, active="tab-3")
    screen = _screen(panel)

    screen._apply_pending_active_tab(saved_uid="uid-2")

    assert panel.active == "tab-2", "вернулись не на ту вкладку, с которой уходили"
    assert panel.switched == ["tab-2"]


@pytest.mark.parametrize("saved_uid", ["", "uid-gone"])
def test_an_unknown_or_empty_uid_leaves_the_restore_alone(saved_uid: str) -> None:
    """A closed tab or a project without the setting must not reset the view."""
    panel = _Panel({"tab-1": "uid-1"}, active="tab-1")
    screen = _screen(panel)

    screen._apply_pending_active_tab(saved_uid=saved_uid)

    assert panel.active == "tab-1"
    assert panel.switched == [], "переключение не нужно — восстановление уже выбрало вкладку"


async def test_sending_a_request_asks_for_its_tab(monkeypatch) -> None:
    """`load_request_in_new_tab` must leave the newly created tab marked as pending."""
    from pentool.tui.screens.repeater.screen import _TabState

    panel = _Panel({"tab-1": "uid-1"}, active="tab-1")
    state = _TabState("tab-2", "Tab 2", tab_uid="uid-2")
    panel.action_new_tab = lambda **_kwargs: "tab-2"  # type: ignore[method-assign]
    # The base layer decides whether the untouched example tab goes; here it just creates.
    panel.claim_or_create = lambda create: create()  # type: ignore[method-assign]
    panel.get_state = lambda _tab_id: state  # type: ignore[method-assign]
    screen = _screen(panel)
    screen._tabs_loaded = False  # the DB restore is still in flight

    screen.load_request_in_new_tab("GET /from-proxy HTTP/1.1\r\n\r\n")

    assert state.request_text.startswith("GET /from-proxy")
    assert screen._pending_active_tab == "tab-2", "активация новой вкладки не запланирована"
    assert panel.active == "tab-1", "экран ещё грузится — активировать сейчас нельзя"
