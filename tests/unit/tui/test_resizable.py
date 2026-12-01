"""ResizableRow / ResizableColumn: the wrappers must place their own dividers.

These tests pin the contract the screens rely on — one line between neighbours, starter
proportions from `ratios`, nested wrappers that do not steal each other's handles — and
they exercise the real widgets through `pilot`, because "a line exists" is a DOM
question and a fake container would answer a different one.
"""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.widgets import Static

from pentool.tui.widgets.resizable import ResizableColumn, ResizableRow
from pentool.tui.widgets.resize_handle import ResizeHandle


class _RowApp(App):
    def __init__(self, ratios: list[float] | None = None, explicit: bool = False) -> None:
        super().__init__()
        self._ratios = ratios
        self._explicit = explicit

    def compose(self) -> ComposeResult:
        with ResizableRow(ratios=self._ratios):
            with Vertical(id="left"):
                yield Static("left")
            with Vertical(id="right"):
                yield Static("right")
            with Vertical(id="third"):
                yield Static("third")


class _NestedApp(App):
    def compose(self) -> ComposeResult:
        with ResizableColumn():
            with ResizableRow():
                with Vertical(id="a"):
                    yield Static("a")
                with Vertical(id="b"):
                    yield Static("b")
            with Vertical(id="bottom"):
                yield Static("bottom")


class _ExplicitApp(App):
    def compose(self) -> ComposeResult:
        with ResizableRow(ratios=[2, 1]):
            with Vertical(id="fixed"):
                yield Static("fixed")
            with Vertical(id="free"):
                yield Static("free")

    def on_mount(self) -> None:
        self.query_one("#fixed").styles.width = 40


async def test_a_divider_per_pair_and_no_more() -> None:
    app = _RowApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        wrapper = app.query_one(ResizableRow)
        assert len(wrapper.panels) == 3, "все три блока должны остаться панелями"
        assert len(wrapper.handles) == 2, "между тремя блоками ровно две линии"
        # The dividers sit between the panels, not after the last one.
        order = [type(child).__name__ for child in wrapper.children]
        assert order == ["Vertical", "ResizeHandle", "Vertical", "ResizeHandle", "Vertical"], order


async def test_remounting_does_not_duplicate_dividers() -> None:
    app = _RowApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        wrapper = app.query_one(ResizableRow)

        wrapper._install_dividers()  # what a second mount pass would do
        await pilot.pause()

        assert len(wrapper.handles) == 2, "повторная установка добавила дубли линий"


async def test_ratios_become_fr_and_survive_a_resize() -> None:
    app = _RowApp(ratios=[2, 1, 1])
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        wrapper = app.query_one(ResizableRow)
        widths = [str(panel.styles.width) for panel in wrapper.panels]

        assert widths == ["2fr", "1fr", "1fr"], widths

        await pilot.resize_terminal(160, 30)
        await pilot.pause()
        after = [str(panel.styles.width) for panel in wrapper.panels]
        assert after == widths, "пропорции не выжили ресайз окна"


async def test_an_explicit_size_is_not_overwritten() -> None:
    app = _ExplicitApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        wrapper = app.query_one(ResizableRow)
        assert str(wrapper.panels[0].styles.width) == "40", "явный размер блока перезаписан"
        assert str(wrapper.panels[1].styles.width) == "1fr", "блок без размера не получил долю"


async def test_nested_wrappers_keep_their_own_dividers() -> None:
    app = _NestedApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        outer = app.query_one(ResizableColumn)
        inner = app.query_one(ResizableRow)

        assert len(outer.handles) == 1, "внешняя обёртка должна видеть только свою линию"
        assert len(inner.handles) == 1, "вложенная обёртка потеряла свою линию"
        assert len(outer.panels) == 2, "вложенная обёртка считается блоком внешней"


async def test_vertical_wrapper_stacks_and_uses_horizontal_lines() -> None:
    app = _NestedApp()
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        outer = app.query_one(ResizableColumn)

        handle = outer.handles[0]
        assert isinstance(handle, ResizeHandle)
        assert handle._vertical is True, "столбец должен ставить горизонтальную линию"
        assert str(outer.panels[0].styles.height) == "1fr"
