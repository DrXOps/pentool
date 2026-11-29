"""A module screen must be hidden before it is mounted, not after.

The owner reported that something still flashes at startup and overlaps the Dashboard. Background mounts
(the `--url` seed creating Target/Proxy while the Dashboard is visible) mounted the screen as
visible and hid it only on the next statement; ContentSwitcher hides children it knows about on
its own refresh, so the newcomer was painted over the Dashboard for a frame.

The test observes the widget's `display` **at the moment `mount()` is called** — that is the
ordering the fix is about.
"""

from __future__ import annotations

from pentool.tui.app import PentoolApp


class _Switcher:
    current = "screen-dashboard"

    def __init__(self) -> None:
        self.display_at_mount: list[bool] = []

    async def mount(self, widget) -> None:  # noqa: ANN001 - Textual API
        self.display_at_mount.append(widget.display)


class _Screen:
    def __init__(self, id: str | None = None, **kwargs) -> None:  # noqa: ANN003
        self.id = id
        self.display = True


def _app(switcher: _Switcher) -> PentoolApp:
    app = object.__new__(PentoolApp)
    app.query_one = lambda *a, **k: switcher  # type: ignore[method-assign]
    return app


async def _mount(app: PentoolApp, switcher: _Switcher, module_id: str = "target") -> _Screen:
    screen = await PentoolApp.mount_module(app, module_id, _Screen)
    assert isinstance(screen, _Screen)
    return screen


async def test_background_mount_hides_the_screen_before_mounting() -> None:
    switcher = _Switcher()
    app = _app(switcher)

    await _mount(app, switcher)

    assert switcher.display_at_mount == [False], (
        "the screen was mounted visible: it would cover the current one for a frame "
        "(the startup flash)"
    )


async def test_shown_module_is_visible_again() -> None:
    """When the mounted id is the switcher's current one, the screen is shown."""
    switcher = _Switcher()
    switcher.current = "screen-target"
    app = _app(switcher)

    screen = await _mount(app, switcher)

    assert switcher.display_at_mount == [False]
    assert screen.display is True
