"""Target must say when its site map is loaded — the --url seed depends on it."""

from __future__ import annotations

import asyncio
import time

from pentool.tui.screens.target.screen import TargetScreen


def _screen() -> TargetScreen:
    screen = object.__new__(TargetScreen)
    screen._sitemap_ready = asyncio.Event()
    return screen


async def test_ready_is_false_until_the_loader_signals() -> None:
    screen = _screen()

    started = time.monotonic()
    ready = await screen.wait_sitemap_ready(timeout=0.05)

    assert ready is False, "загрузка карты ещё не прошла, а сид считает её готовой"
    assert time.monotonic() - started >= 0.05


async def test_ready_turns_true_when_the_loader_finishes() -> None:
    screen = _screen()

    async def finish() -> None:
        await asyncio.sleep(0.01)
        screen._sitemap_ready.set()

    asyncio.create_task(finish())
    assert await screen.wait_sitemap_ready(timeout=1.0) is True


async def test_a_project_switch_resets_readiness() -> None:
    """A new project means a new read: the seed must not add into a swapped map."""
    screen = _screen()
    screen._sitemap_ready.set()

    # `_switch_project` clears the flag before closing the old API.
    from unittest.mock import AsyncMock

    screen._close_target_api = AsyncMock()  # type: ignore[method-assign]
    screen._get_api = lambda: None  # type: ignore[method-assign]
    screen._load_sitemap = lambda: None  # type: ignore[method-assign]

    await screen._switch_project(is_new=True)

    assert not screen._sitemap_ready.is_set(), "после смены проекта карта снова не загружена"


def test_the_seed_waits_for_readiness() -> None:
    """The app's handler awaits `wait_sitemap_ready` before adding the host."""
    import inspect

    from pentool.tui.app import PentoolApp

    source = inspect.getsource(PentoolApp.on_send_url_to_target)
    assert "wait_sitemap_ready" in source, "сид добавляет хост, не дождавшись загрузки карты"
    assert source.index("wait_sitemap_ready") < source.index("add_request_from_proxy")
