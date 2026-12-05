"""Repeater (and every other screen) sends text into Utils → Decoder/Comparer.

BUG-32: the hand-off asked for modules called ``decoder``/``comparer``, which do not
exist any more — the three tools are sub-tabs of the Utils module
(`utils/screen.py`, `UTILS_TABS`), so `ensure_module_screen("decoder")` returned
nothing and the buttons looked dead.
"""

from __future__ import annotations

import types

from pentool.tui.mixins.app_mixin import AppMixin


class _Tool:
    def __init__(self, left_text: str = "") -> None:
        self.loaded: list[tuple[str, str]] = []
        self._left_text = left_text

    def query_one(self, _selector: str):
        return types.SimpleNamespace(content_widget=types.SimpleNamespace(text=self._left_text))

    def load_text(self, text: str) -> None:
        self.loaded.append(("text", text))

    def load_left(self, text: str, label: str = "Left") -> None:
        self.loaded.append(("left", text))

    def load_right(self, text: str, label: str = "Right") -> None:
        self.loaded.append(("right", text))


class _Utils:
    def __init__(self, tool: _Tool | None) -> None:
        self.selected: list[str] = []
        self._tool = tool

    def select_subtab(self, kind: str) -> None:
        self.selected.append(kind)

    def _active_tool(self):
        return self._tool


class _App:
    def __init__(self, utils: _Utils | None) -> None:
        self._utils = utils
        self.ensured: list[str] = []
        self.switched: list[str] = []

    async def ensure_module_screen(self, module_id: str, _expect: type | None = None):
        self.ensured.append(module_id)
        return self._utils

    def action_switch_module(self, module_id: str) -> None:
        self.switched.append(module_id)


class _Host(AppMixin):
    def __init__(self, app: _App) -> None:
        self.app = app
        self.notifications: list[str] = []

    def notify_user(self, message: str, **_kw) -> None:  # noqa: ANN003
        self.notifications.append(message)


async def test_decoder_goes_through_the_utils_module() -> None:
    tool = _Tool()
    utils = _Utils(tool)
    app = _App(utils)
    host = _Host(app)

    await host._send_to_decoder("GET / HTTP/1.1\r\nHost: a\r\n\r\n")

    assert app.ensured == ["utils"], "decoder is a Utils sub-tab, not a module of its own"
    assert utils.selected == ["decoder"]
    assert tool.loaded == [("text", "GET / HTTP/1.1\r\nHost: a\r\n\r\n")]
    assert app.switched == ["utils"]
    assert any("Decoder" in note for note in host.notifications)


async def test_comparer_loads_the_free_side() -> None:
    tool = _Tool()
    host = _Host(_App(_Utils(tool)))

    await host._send_to_comparer("first", label="Repeater Request")
    assert tool.loaded == [("left", "first")]

    tool.loaded.clear()
    tool._left_text = "already here"
    await host._send_to_comparer("second")
    assert tool.loaded == [("right", "second")]


async def test_empty_text_sends_nothing() -> None:
    app = _App(_Utils(_Tool()))
    host = _Host(app)

    await host._send_to_decoder("   ")

    assert app.ensured == []
    assert host.notifications == ["No text to send"]


async def test_missing_utils_reports_instead_of_failing_silently() -> None:
    app = _App(None)
    host = _Host(app)

    await host._send_to_comparer("GET / HTTP/1.1")

    assert app.switched == []
    assert host.notifications == ["Comparer is unavailable"]
