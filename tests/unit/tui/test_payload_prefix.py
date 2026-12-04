"""Payload prefix: config, Intruder injection, and the marker in the response.

BUG-36 (owner request): a user-defined prefix, a "use prefix" checkbox; when on, the
prefix goes to the beginning of the changed value, and the response highlights it and
jumps to the first occurrence so a reflection is found without reading the body.
"""

from __future__ import annotations

import types

from pentool.core.config import Config, get_payload_prefix, override_config
from pentool.tui.screens.intruder.screen import IntruderScreen


def _cfg(**kwargs) -> Config:  # noqa: ANN003
    return Config(**kwargs)


def test_prefix_applies_only_when_enabled_and_non_empty() -> None:
    with override_config(_cfg(payload_prefix="xsspwn", payload_prefix_enabled=True)):
        assert get_payload_prefix() == "xsspwn"
    with override_config(_cfg(payload_prefix="xsspwn", payload_prefix_enabled=False)):
        assert get_payload_prefix() == ""
    with override_config(_cfg(payload_prefix="   ", payload_prefix_enabled=True)):
        assert get_payload_prefix() == ""


def test_config_carries_the_two_fields() -> None:
    cfg = Config()
    assert hasattr(cfg, "payload_prefix")
    assert hasattr(cfg, "payload_prefix_enabled")


def test_processing_prepends_the_prefix_to_the_processed_value(monkeypatch) -> None:  # noqa: ANN001
    screen = object.__new__(IntruderScreen)
    monkeypatch.setattr(IntruderScreen, "_payload_prefix", staticmethod(lambda: "xsspwn"))

    assert screen._apply_processing("alert(1)", ["url_encode"]) == "xsspwnalert%281%29"

    monkeypatch.setattr(IntruderScreen, "_payload_prefix", staticmethod(lambda: ""))
    assert screen._apply_processing("alert(1)", ["url_encode"]) == "alert%281%29"


def test_scroll_to_match_selects_the_first_occurrence(monkeypatch) -> None:  # noqa: ANN001
    from pentool.tui.widgets.content_panel import ContentPanel

    panel = object.__new__(ContentPanel)
    calls: list[object] = []

    class _Area:
        text = "HTTP/1.1 200 OK\n\n<body>aaa xsspwn bbb</body>"

        def move_cursor(self, pos, center: bool = False) -> None:
            calls.append(("move", pos, center))

        @property
        def selection(self) -> object:
            return None

        @selection.setter
        def selection(self, value) -> None:  # noqa: ANN001
            calls.append(("select", value))

    area = _Area()
    monkeypatch.setattr(panel, "query_one", lambda *_a, **_k: area, raising=False)

    assert panel.scroll_to_match("xsspwn") is True
    move = calls[0]
    assert move[0] == "move"
    assert move[1] == (2, 10), "row/column of the marker inside the body"
    assert move[2] is True, "the view centres the match"
    assert calls[1][0] == "select"


def test_no_match_scrolls_nowhere(monkeypatch) -> None:  # noqa: ANN001
    from pentool.tui.widgets.content_panel import ContentPanel

    panel = object.__new__(ContentPanel)
    monkeypatch.setattr(
        panel,
        "query_one",
        lambda *_a, **_k: types.SimpleNamespace(text="nothing here", move_cursor=lambda *_x: None),
        raising=False,
    )

    assert panel.scroll_to_match("xsspwn") is False
