"""Tool handler discovery: every module in pentool.mcp.handlers contributes TOOLS/HANDLERS."""

from __future__ import annotations

import importlib
import pkgutil
from typing import Any

ALL_TOOLS: list[dict] = []
ALL_HANDLERS: dict[str, Any] = {}
ACTIVE_TOOL_NAMES: set[str] = set()
PRO_FEATURE_MAP: dict[str, str] = {}
SCOPE_GUARDED_TOOLS: set[str] = set()
RATE_LIMIT_MAP: dict[str, tuple[int, int]] = {}


def _load() -> None:
    for info in pkgutil.iter_modules(__path__):
        mod = importlib.import_module(f"{__name__}.{info.name}")
        for tool in getattr(mod, "TOOLS", []):
            name = tool.get("name")
            if not name:
                continue
            if name in ALL_HANDLERS:
                raise RuntimeError(f"duplicate MCP tool name: {name}")
            ALL_TOOLS.append(tool)
        ALL_HANDLERS.update(getattr(mod, "HANDLERS", {}))
        ACTIVE_TOOL_NAMES.update(getattr(mod, "ACTIVE_TOOLS", set()) or set())
        PRO_FEATURE_MAP.update(getattr(mod, "PRO_FEATURES", {}) or {})
        SCOPE_GUARDED_TOOLS.update(getattr(mod, "SCOPE_GUARDED", set()) or set())
        RATE_LIMIT_MAP.update(getattr(mod, "RATE_LIMITS", {}) or {})


_load()
