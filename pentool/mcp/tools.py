"""Read-only MCP tool descriptors and handlers (plain sqlite3, stdlib only).

This module is a front-end layer: it must not import pentool.modules,
pentool.storage or pentool.core.db_schema. It opens the project database
directly with sqlite3 in read-only mode and fails defensively.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MAX_TEXT = 500
_HEADER_RE = re.compile(
    r"(?im)^(\s*(?:cookie|authorization|set-cookie)\s*:\s*)(.+)$"
)


_PRO_FEATURES: dict[str, str] = {
    "scan_status": "scanner_pro",
    "findings_list": "scanner_pro",
}


def _license_allows(tool_name: str) -> bool:
    """Whether the current licence grants the PRO feature behind *tool_name*."""
    feature = _PRO_FEATURES.get(tool_name)
    if feature is None:
        return True
    try:
        from pentool.core.license import get_session_license

        return bool(get_session_license().has_feature(feature))
    except Exception:
        logger.warning("mcp: license check failed for %s", tool_name, exc_info=True)
        return False


def _mask(text: str) -> str:
    """Mask values of header-like fields (Cookie/Authorization/Set-Cookie)."""
    return _HEADER_RE.sub(r"\1***", text)


def _clean(value: Any) -> tuple[Any, bool]:
    """Mask header-like values and truncate long strings to MAX_TEXT."""
    if not isinstance(value, str):
        return value, False
    masked = _mask(value)
    if len(masked) > MAX_TEXT:
        return masked[:MAX_TEXT], True
    return masked, False


def _clean_item(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    truncated = False
    for key, value in item.items():
        cleaned, was_cut = _clean(value)
        out[key] = cleaned
        truncated = truncated or was_cut
    if truncated:
        out["truncated"] = True
    return out


def _not_configured() -> dict[str, Any]:
    return {"error": "project_database_not_configured", "items": [], "total": 0}


def _connect(db_path: str) -> sqlite3.Connection:
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _clamp(value: Any, low: int, high: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, n))


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _db_error(exc: Exception) -> dict[str, Any]:
    return {"error": f"database_error: {exc}", "items": [], "total": 0}


def _scan_status(args: dict[str, Any], db_path: str) -> dict[str, Any]:
    scan_id = args.get("scan_id")
    with _connect(db_path) as conn:
        if not _table_exists(conn, "scanner_tabs"):
            return {"error": "table_not_found: scanner_tabs", "items": [], "total": 0}
        if scan_id:
            rows = conn.execute(
                "SELECT tab_uid, tab_name, target_url, updated_at FROM scanner_tabs "
                "WHERE tab_uid = ? OR CAST(id AS TEXT) = ?",
                (str(scan_id), str(scan_id)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT tab_uid, tab_name, target_url, updated_at FROM scanner_tabs "
                "ORDER BY id DESC LIMIT 1"
            ).fetchall()
    items = [_clean_item(dict(r)) for r in rows]
    total = len(items)
    state = "idle" if not items else "active"
    return {
        "scan_id": scan_id,
        "state": state,
        "progress": None,
        "items": items,
        "total": total,
    }


def _findings_list(args: dict[str, Any], db_path: str) -> dict[str, Any]:
    severity = args.get("severity")
    ftype = args.get("type")
    limit = _clamp(args.get("limit"), 1, 50, 20)
    offset = _clamp(args.get("offset"), 0, 10**9, 0)
    where: list[str] = []
    params: list[Any] = []
    if severity:
        where.append("severity = ?")
        params.append(str(severity))
    if ftype:
        where.append("type = ?")
        params.append(str(ftype))
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with _connect(db_path) as conn:
        if not _table_exists(conn, "vulnerabilities"):
            return {"error": "table_not_found: vulnerabilities", "items": [], "total": 0}
        total = conn.execute(
            f"SELECT COUNT(*) FROM vulnerabilities{clause}", params
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT id, type, name, severity, host, url, parameter, payload, evidence, "
            f"timestamp FROM vulnerabilities{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    items = [_clean_item(dict(r)) for r in rows]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _proxy_history(args: dict[str, Any], db_path: str) -> dict[str, Any]:
    host = args.get("host")
    method = args.get("method")
    status = args.get("status")
    limit = _clamp(args.get("limit"), 1, 50, 20)
    offset = _clamp(args.get("offset"), 0, 10**9, 0)
    where: list[str] = []
    params: list[Any] = []
    if host:
        where.append("host = ?")
        params.append(str(host))
    if method:
        where.append("UPPER(method) = UPPER(?)")
        params.append(str(method))
    if status is not None:
        where.append("status_code = ?")
        params.append(_clamp(status, 0, 999, 0))
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with _connect(db_path) as conn:
        if not _table_exists(conn, "requests"):
            return {"error": "table_not_found: requests", "items": [], "total": 0}
        total = conn.execute(
            f"SELECT COUNT(*) FROM requests{clause}", params
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT id, timestamp, host, method, url, status_code, length, mime_type "
            f"FROM requests{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    items = [_clean_item(dict(r)) for r in rows]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _scan_status_handler(args: dict[str, Any], db_path: str) -> dict[str, Any]:
    return _scan_status(args, db_path)


def _findings_list_handler(args: dict[str, Any], db_path: str) -> dict[str, Any]:
    return _findings_list(args, db_path)


def _proxy_history_handler(args: dict[str, Any], db_path: str) -> dict[str, Any]:
    return _proxy_history(args, db_path)


_HANDLERS = {
    "scan_status": _scan_status_handler,
    "findings_list": _findings_list_handler,
    "proxy_history": _proxy_history_handler,
}

#: Tools that only read; a future write tool is listed here when it gains a handler.
READ_ONLY_TOOLS = frozenset(_HANDLERS)

_LIMIT_OFFSET = {
    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
    "offset": {"type": "integer", "minimum": 0},
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "scan_status",
        "description": "State and progress of a scan by id (or the latest scan).",
        "inputSchema": {
            "type": "object",
            "properties": {"scan_id": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "findings_list",
        "description": "List findings from the project database (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "severity": {"type": "string"},
                "type": {"type": "string"},
                **_LIMIT_OFFSET,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "proxy_history",
        "description": "Proxy HTTP history metadata from the project database (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "method": {"type": "string"},
                "status": {"type": "integer"},
                **_LIMIT_OFFSET,
            },
            "additionalProperties": False,
        },
    },
]


def call_tool(
    name: str,
    arguments: dict[str, Any] | None,
    db_path: str | None,
    read_only: bool = False,
) -> dict[str, Any]:
    """Dispatch a tool call. All current tools are read-only; unknown names error."""
    if read_only and name not in READ_ONLY_TOOLS:
        return {"error": "tool_blocked_in_read_only_mode"}
    handler = _HANDLERS.get(name)
    if handler is None:
        return {"error": f"unknown_tool: {name}"}
    if not _license_allows(name):
        return {"error": f"license_required: {name} needs PRO (scanner_pro)"}
    if not db_path:
        return _not_configured()
    args = arguments if isinstance(arguments, dict) else {}
    try:
        return handler(args, db_path)
    except (sqlite3.Error, OSError, ValueError) as exc:
        return _db_error(exc)
    except Exception as exc:  # defensive: never traceback to the agent
        logger.exception("mcp tool %s failed unexpectedly", name)
        return {"error": f"internal_error: {exc}", "items": [], "total": 0}


__all__ = ["TOOLS", "call_tool"]
