"""A lazily mounted screen is only revealed once `wait_until_ready()` finishes.

Intruder assembles its first tab's body over a few message frames (add_pane
retry, TabCreated, restore worker). Showing the screen as soon as mount()
returned painted the tab strip and an empty pane for several frames — the
owner's "Intruder opens half-loaded". `mount_module` now awaits the screen's
`wait_until_ready()` while it is still hidden, and the lifecycle manager keeps
the outgoing screen visible until then.
"""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp


class _Switcher:
    current = "screen-dashboard"

    def __init__(self) -> None:
        self.display_at_mount: list[bool] = []

    async def mount(self, widget) -> None:  # noqa: ANN001 - Textual API
        self.display_at_mount.append(widget.display)


def _app(switcher) -> PentoolApp:
    app = object.__new__(PentoolApp)
    app.query_one = lambda *a, **k: switcher  # type: ignore[method-assign]
    return app


@pytest.mark.asyncio
async def test_wait_until_ready_runs_before_the_screen_is_shown() -> None:
    switcher = _Switcher()
    app = _app(switcher)
    seen: list[bool] = []

    class _Screen:
        def __init__(self, id: str | None = None, **kwargs) -> None:  # noqa: ANN003
            self.id = id
            self.display = True

        async def wait_until_ready(self) -> None:
            seen.append(self.display)

    screen = await app.mount_module("target", _Screen)
    assert isinstance(screen, _Screen)
    assert switcher.display_at_mount == [False], "still mounted hidden"
    assert seen == [False], "wait_until_ready must run while the screen is hidden"


@pytest.mark.asyncio
async def test_wait_until_ready_is_optional_and_errors_do_not_block_mount() -> None:
    switcher = _Switcher()
    app = _app(switcher)

    class _PlainScreen:
        def __init__(self, id: str | None = None, **kwargs) -> None:  # noqa: ANN003
            self.id = id
            self.display = True

    screen = await app.mount_module("target", _PlainScreen)
    assert isinstance(screen, _PlainScreen)

    class _BrokenScreen:
        def __init__(self, id: str | None = None, **kwargs) -> None:  # noqa: ANN003
            self.id = id
            self.display = True

        async def wait_until_ready(self) -> None:
            raise RuntimeError("boom")

    still_mounted = await app.mount_module("target", _BrokenScreen)
    assert isinstance(still_mounted, _BrokenScreen), "a failed wait must not lose the screen"


@pytest.mark.asyncio
async def test_screen_keeps_the_outgoing_visible_until_ready() -> None:
    """The screen is shown only after the readiness wait, in one switch tick."""
    from pentool.tui.screen_lifecycle import LazyScreenManager

    class _Host:
        def __init__(self) -> None:
            self.mounted: list[str] = ["dashboard"]
            self.visible: str | None = "dashboard"
            self.calls: list[tuple[str, str]] = []

        def mounted_modules(self) -> frozenset[str]:
            return frozenset(self.mounted)

        def get_module(self, module_id: str):
            return module_id if module_id in self.mounted else None

        async def mount_module(self, module_id: str, screen_class):
            self.calls.append(("mount", module_id))
            assert self.visible == "dashboard", "the outgoing screen must stay visible during mount"
            self.mounted.append(module_id)
            return screen_class(module_id)

        async def unmount_module(self, module_id: str) -> None:
            self.calls.append(("unmount", module_id))
            self.mounted.remove(module_id)

        def show_module(self, module_id: str) -> None:
            self.calls.append(("show", module_id))
            self.visible = module_id

        def hide_module(self, module_id: str) -> None:
            self.calls.append(("hide", module_id))

        def busy_modules(self) -> frozenset[str]:
            return frozenset()

    class _Screen:
        def __init__(self, module_id: str) -> None:
            self.module_id = module_id

    host = _Host()
    manager = LazyScreenManager(host, registry=lambda _id: _Screen)

    await manager.activate("proxy")

    assert host.calls == [
        ("mount", "proxy"),
        ("hide", "dashboard"),
        ("show", "proxy"),
        ("unmount", "dashboard"),
    ]
    assert host.visible == "proxy"


@pytest.mark.asyncio
async def test_first_paint_after_a_module_switch_is_already_settled(monkeypatch) -> None:
    """No partially laid-out frame reaches the terminal.

    Textual paints by diff: a screen revealed before its layout passes run paints
    only the chrome, and the terminal keeps the previous screen's cells in the
    rest of the area — the "piece of the Dashboard stays under Proxy" report.
    The switch is batched and the layout passes are driven before the first
    paint, so the very first non-batch display already shows the Proxy body at
    its full size.
    """
    from textual.app import App

    from pentool.tui.app import PentoolApp

    seen: list[tuple[int, bool, int]] = []
    original_display = App._display

    def display(self, screen, renderable):  # noqa: ANN001 - Textual API
        if renderable is not None:
            proxy = self.module_screen("proxy")
            height = 0
            if proxy is not None:
                try:
                    height = proxy.query_one("#tab-http-history-body").region.height
                except Exception:
                    height = 0
            seen.append((self._batch_count, proxy is not None, height))
        return original_display(self, screen, renderable)

    monkeypatch.setattr(App, "_display", display)

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 44)) as pilot:
        await pilot.pause()
        seen.clear()
        app.action_switch_module("proxy")
        for _ in range(60):
            await pilot.pause()
            if app.module_screen("proxy") is not None and app.module_screen("proxy").display:
                break
        await pilot.pause()

    painted = [entry for entry in seen if entry[0] == 0]
    assert painted, "the switch produced no painted frame at all"
    first = painted[0]
    assert first[1] and first[2] > 0, (
        "the first painted frame after switching to Proxy has an empty tab body — "
        "the old screen's cells stay visible in that gap"
    )
