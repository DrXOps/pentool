"""Project-scoped custom request header.

The setting is stored in the project database (``project_settings`` under one
JSON value) and mirrored into :mod:`pentool.utils.custom_headers`, which is what
every request path reads. Opening another project replaces the active header;
changing it in Settings updates it immediately (and pushes it to the proxy
daemon, which runs in its own process).

Legacy configuration keys ``scan_marker_enabled``/``scan_marker_name``/
``scan_marker_value`` are still honoured as the initial template for a project
that has no stored value yet; once a project has its own value, the global
keys no longer affect it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pentool.core.logging import get_logger
from pentool.services import project_settings
from pentool.utils import custom_headers as _active

logger = get_logger(__name__)

#: Key inside ``project_settings`` (the value is a JSON object).
SETTING_KEY = "custom_header"


@dataclass(frozen=True)
class CustomHeader:
    """Enabled/name/value of the project's custom request header."""

    enabled: bool = False
    name: str = ""
    value: str = ""

    def is_active(self) -> bool:
        return bool(self.enabled and self.name.strip())

    def as_headers(self) -> dict[str, str]:
        return {self.name.strip(): self.value} if self.is_active() else {}

    def as_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "name": self.name, "value": self.value}


def validate(name: str, value: str) -> str | None:
    """Return a human-readable problem, or ``None`` when the pair is usable."""
    name = (name or "").strip()
    if not name:
        return "header name is required"
    if ":" in name or any(ch in name for ch in "\r\n"):
        return "header name must not contain ':' or a newline"
    if any(ch in (value or "") for ch in "\r\n"):
        return "header value must not contain a newline"
    return None


def _parse(raw: str | None) -> CustomHeader:
    if not raw:
        return CustomHeader()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.warning("custom header setting is not valid JSON — ignored: %s", exc)
        return CustomHeader()
    if not isinstance(data, dict):
        logger.warning("custom header setting is not an object — ignored")
        return CustomHeader()
    header = CustomHeader(
        enabled=bool(data.get("enabled", False)),
        name=str(data.get("name") or "").strip(),
        value=str(data.get("value") or ""),
    )
    problem = validate(header.name, header.value) if header.enabled else None
    if problem:
        logger.warning("custom header setting is invalid (%s) — ignored", problem)
        return CustomHeader()
    return header


def _from_config(config: Any | None) -> CustomHeader:
    """Legacy global ``scan_marker_*`` keys as the project's initial template."""
    if config is None:
        try:
            from pentool.core.config import get_config

            config = get_config()
        except Exception:
            # An unreadable config means there is no legacy template to migrate;
            # the project's own stored value (if any) is still used by the caller.
            logger.warning("custom header: config not read for legacy template", exc_info=True)
            return CustomHeader()
    try:
        enabled = bool(getattr(config, "scan_marker_enabled", False))
        name = str(getattr(config, "scan_marker_name", "") or "").strip()
        value = str(getattr(config, "scan_marker_value", "") or "")
    except Exception:  # noqa: BLE001 — a malformed config just means "no header"
        return CustomHeader()
    if not enabled or not name or validate(name, value):
        return CustomHeader()
    return CustomHeader(enabled=True, name=name, value=value)


def apply(header: CustomHeader) -> None:
    """Make *header* the process-wide active header (or clear it when disabled)."""
    _active.set_headers(header.as_headers())


async def read(db_path: str, *, config: Any | None = None) -> CustomHeader:
    """Read the project's header without writing anything (UI prefill path)."""
    raw = await project_settings.get_setting(db_path, SETTING_KEY, None) if db_path else None
    if raw is None:
        return _from_config(config)
    return _parse(raw)


async def save(db_path: str, header: CustomHeader) -> None:
    """Persist *header* in the project database and make it active immediately."""
    if not db_path:
        raise ValueError("no project is open")
    if header.enabled:
        problem = validate(header.name, header.value)
        if problem:
            raise ValueError(problem)
    clean = CustomHeader(header.enabled, header.name.strip(), header.value)
    await project_settings.set_setting(db_path, SETTING_KEY, json.dumps(clean.as_dict(), ensure_ascii=False))
    apply(clean)


async def load_and_apply(db_path: str, *, config: Any | None = None) -> CustomHeader:
    """Load the header for *db_path*, migrating a legacy config value once.

    Called on project switch, app startup and before a CLI/headless scan. The
    legacy global marker (if enabled) is copied into the project's settings on
    first load, so an existing installation keeps its header while subsequent
    edits stay per-project.
    """
    raw = await project_settings.get_setting(db_path, SETTING_KEY, None) if db_path else None
    if raw is not None:
        header = _parse(raw)
        apply(header)
        return header

    header = _from_config(config)
    if not db_path:
        apply(header)
        return header
    if header.is_active():
        try:
            await save(db_path, header)
            logger.info("custom header: legacy marker copied into this project (%s)", header.name)
            return header
        except Exception:  # DB may be read-only/locked; still apply in memory
            logger.warning("custom header: could not persist legacy marker", exc_info=True)
    apply(header)
    return header
