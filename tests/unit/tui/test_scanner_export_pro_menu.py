"""Scanner export menu: PRO formats stay visible (marked) without a licence.

They used to be absent from the menu for free users — the licence then looked like it *removed*
features instead of adding them. Now the items are there with a lock marker and the click says
where to activate.
"""

from __future__ import annotations

import types
from pathlib import Path

import pytest

PRO_SCREEN = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "tui" / "screens" / "scanner" / "screen.py"

pytestmark = pytest.mark.skipif(not PRO_SCREEN.is_file(), reason="PRO tree not checked out")


def _screen(monkeypatch, *, pro: bool):
    from pentool.tui.screens.scanner.screen import ScannerScreen

    screen = object.__new__(ScannerScreen)
    captured: dict = {}

    class _App:
        def show_context_menu(self, items, x, y, callback=None):
            captured["items"] = items
            captured["callback"] = callback

        def notify(self, *args, **kwargs):
            captured["notified"] = (args, kwargs)

    monkeypatch.setattr(ScannerScreen, "app", property(lambda _self: _App()), raising=False)
    monkeypatch.setattr(
        "pentool.core.license.get_session_license",
        lambda: types.SimpleNamespace(has_feature=lambda _feature: pro),
    )
    button = types.SimpleNamespace(region=types.SimpleNamespace(x=0, y=0))
    screen._open_export_menu(button)
    return captured


def test_pro_formats_are_marked_and_present_without_a_licence(monkeypatch) -> None:
    captured = _screen(monkeypatch, pro=False)
    labels = [label for _action, label in captured["items"]]

    assert any("PRO" in label and "🔒" in label for label in labels), (
        "PRO-форматы исчезли из меню — лицензия выглядит как удаление функций"
    )


def test_selecting_a_pro_format_without_a_licence_explains(monkeypatch) -> None:
    captured = _screen(monkeypatch, pro=False)

    captured["callback"]("h1_json")

    assert "notified" in captured
    assert "PRO" in str(captured["notified"])


def test_with_a_licence_the_formats_are_plain(monkeypatch) -> None:
    captured = _screen(monkeypatch, pro=True)
    labels = [label for _action, label in captured["items"]]

    assert not any("🔒" in label for label in labels)
