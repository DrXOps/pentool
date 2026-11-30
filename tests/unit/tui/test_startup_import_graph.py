"""Guard: what the TUI imports before its first frame.

The measurement, the budget and the list of packages that must stay off the
launch path live in `tools/launch_path.py` — one implementation shared with the
`tui.launch_path` fact (`tools/verify_facts.py`), so the test and the fact can
never disagree about what "the launch path" means.

Why this exists: a launch mounts Dashboard only, but until 2026-12-01 the way
there imported all twelve screens, the PRO scanner engine, `pyarrow`,
`textual_fastdatatable`, `aiohttp` and `cryptography` — 121 modules, 1.5 MiB of
source, every file a 9p round-trip when the checkout lives on `/mnt/d`. The four
eager import sites (screens package, screen registry, API facade, `api/proxy_api`)
now resolve names on demand; this test keeps them that way.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_TOOL = ROOT / "tools" / "launch_path.py"


def _tool():
    spec = importlib.util.spec_from_file_location("launch_path", _TOOL)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_heavy_modules_are_not_on_the_launch_path() -> None:
    tool = _tool()
    found = tool.forbidden_on_launch()
    assert not found, (
        "эти модули снова импортируются до первого кадра — экран или фасад вернулся "
        f"к импорту на уровне модуля: {found}"
    )


def test_launch_path_stays_within_budget() -> None:
    tool = _tool()
    internal = tool.internal_modules()
    assert len(internal) <= tool.MODULE_BUDGET, (
        f"путь запуска вырос до {len(internal)} модулей (бюджет {tool.MODULE_BUDGET}); "
        "добавляйте экраны и API через ленивые фасады, а не импортом на уровне модуля"
    )


def test_the_walker_sees_the_app_itself() -> None:
    """A walker that silently finds nothing would make the two tests above pass."""
    tool = _tool()
    imported = tool.imported_on_launch()
    assert "pentool.tui.app" in imported
    assert "pentool.tui.screen_lifecycle" in imported
