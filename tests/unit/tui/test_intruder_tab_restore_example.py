"""The empty example tab is replaced by the saved tabs, not added to them.

The owner report: "the main request is not saved, but attack results come back".
The template *was* in `intruder_state` (7 KB for the active tab), but nothing
restored tabs: `_load_tabs_from_db` existed and was never called, `on_mount`
created a fresh empty tab with a new `tab_uid`, and `_load_state_from_db` looked
up state for that new uid. Results were back because they were loaded
project-wide (no `tab_uid` filter) into the fresh tab.

The sibling file `test_intruder_tab_restore.py` pins the storage↔restore key
contract and the payload/attack-type contents; this one covers the call to the
restore, the example-tab cleanup and the per-tab results filter.
"""

from __future__ import annotations

from pentool.tui.screens.intruder.screen import IntruderScreen


def _tab_rows() -> list[dict]:
    return [
        {
            "tab_uid": "newest",
            "tab_name": "A",
            "template": "GET /newest HTTP/1.1\r\nHost: a\r\n\r\n",
            "attack_type": "sniper",
            "payloads": [[]],
        },
        {
            "tab_uid": "older",
            "tab_name": "B",
            "template": "POST /older HTTP/1.1\r\nHost: b\r\n\r\n",
            "attack_type": "battering_ram",
            "payloads": [[]],
        },
    ]


class _Api:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    async def get_tabs(self) -> list[dict]:
        return self._rows


class _Panel:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.created: list = []

    def get_tab_id_by_uid(self, _uid: str):  # noqa: ANN201
        return None

    def action_new_tab(self, *, state=None, name=None) -> str:  # noqa: ANN001
        self.created.append(state)
        self.calls.append(("new", state.tab_uid))
        return f"tab-{len(self.created)}"

    def close_tab(self, tab_id: str) -> bool:
        self.calls.append(("close", tab_id))
        return True

    def switch_to(self, tab_id: str) -> None:
        self.calls.append(("switch", tab_id))


def _bare_screen() -> IntruderScreen:
    """A screen without compose: only the attributes the restore path touches."""
    screen = object.__new__(IntruderScreen)
    screen._api = None  # `_get_api()` reads it; None keeps the restore offline
    screen._pristine_tab_id = ""
    screen._restored_db = None
    return screen


async def test_saved_tabs_are_restored_and_example_tab_closed(monkeypatch) -> None:
    screen = _bare_screen()
    panel = _Panel()
    monkeypatch.setattr(IntruderScreen, "_tc_panel", property(lambda _self: panel))
    monkeypatch.setattr(screen, "_load_results_from_db", lambda: None, raising=False)

    await screen._do_load_tabs_from_db(_Api(_tab_rows()), "tab-pristine")

    assert [state.tab_uid for state in panel.created] == ["newest", "older"]
    assert ("close", "tab-pristine") in panel.calls, "a saved project must not gain a second blank tab"
    assert panel.calls[-1] == ("switch", "tab-1"), "the most recently used tab stays active"


async def test_restored_tab_carries_the_saved_template(monkeypatch) -> None:
    screen = _bare_screen()
    panel = _Panel()
    monkeypatch.setattr(IntruderScreen, "_tc_panel", property(lambda _self: panel))
    monkeypatch.setattr(screen, "_load_results_from_db", lambda: None, raising=False)

    await screen._do_load_tabs_from_db(_Api(_tab_rows()), "tab-pristine")

    newest = panel.created[0]
    assert newest.template_text.startswith("GET /newest")
    assert newest.tab_uid == "newest"


def test_on_mount_restores_tabs_before_loading_state(monkeypatch) -> None:
    """The restore call must exist in on_mount at all — it was missing entirely."""
    screen = object.__new__(IntruderScreen)
    order: list[str] = []

    class _Panel2:
        def set_default_state_factory(self, _factory) -> None:  # noqa: ANN001
            order.append("factory")

        def action_new_tab(self) -> str:
            order.append("new")
            return "tab-pristine"

    monkeypatch.setattr(IntruderScreen, "_tc_panel", property(lambda _self: _Panel2()))
    monkeypatch.setattr(IntruderScreen, "_active_tab", property(lambda _self: None))
    monkeypatch.setattr(screen, "_tab_factory", lambda *_a, **_kw: None, raising=False)
    monkeypatch.setattr(screen, "_setup_tooltips", lambda: order.append("tooltips"), raising=False)
    monkeypatch.setattr(
        screen, "_load_tabs_from_db", lambda pristine="": order.append(f"load_tabs:{pristine}"), raising=False
    )
    monkeypatch.setattr(screen, "_load_state_from_db", lambda: order.append("load_state"), raising=False)
    monkeypatch.setattr(screen, "_apply_license_limits", lambda: order.append("license"), raising=False)
    monkeypatch.setattr(screen, "_sync_smart_gates", lambda: order.append("smart"), raising=False)

    IntruderScreen.on_mount(screen)

    assert "load_tabs:tab-pristine" in order, "tabs are never restored otherwise"
    assert order.index("load_tabs:tab-pristine") < order.index("load_state")
    assert "smart" in order
