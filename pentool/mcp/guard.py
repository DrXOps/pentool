"""Scope guard, argument clamping, IP denylist and rate limits for agent MCP tools."""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import sqlite3
import time
import urllib.parse
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)

try:  # optional helper from a sibling module; tolerate absence
    from pentool.mcp.masking import clamp as _external_clamp  # type: ignore
except (ImportError, AttributeError):  # pragma: no cover - fallback path
    _external_clamp = None  # type: ignore


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------


def _normalise_host(value: str) -> str:
    """Lowercase, strip port and trailing dot from a host(port) value."""
    host = (value or "").strip().lower().rstrip(".")
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end != -1 else host
    return host.split(":", 1)[0].split("/", 1)[0].rstrip(".")


def hosts_of(target: str) -> list[str]:
    """Extract every plausible lowercase hostname from a URL, raw HTTP request or host:port.

    For a raw HTTP request this covers the host of an absolute-form request
    line (``GET http://host/path HTTP/1.1``) and every ``Host:`` header line;
    the result is de-duplicated in first-seen order.
    """
    text = (target or "").strip()
    if not text:
        return []
    found: list[str] = []

    def _add(value: str) -> None:
        host = _normalise_host(value)
        if host and host not in found:
            found.append(host)

    lines = text.splitlines()
    first = lines[0] if lines else ""
    if " HTTP/" in first:
        parts = first.split(" HTTP/", 1)[0].split()
        if len(parts) >= 2 and "://" in parts[1]:
            try:
                _add(urllib.parse.urlsplit(parts[1]).hostname or "")
            except ValueError:
                pass
        for line in lines[1:]:
            stripped = line.strip()
            if stripped.lower().startswith("host:"):
                _add(stripped.split(":", 1)[1].strip())
        return found
    if "://" in text:
        try:
            _add(urllib.parse.urlsplit(text).hostname or "")
        except ValueError:
            pass
        return found
    _add(text.split("/", 1)[0])
    return found


def host_of(target: str) -> str:
    """Extract a lowercase hostname from a URL, raw HTTP request or host:port."""
    hosts = hosts_of(target)
    return hosts[0] if hosts else ""


def merge_scope(*lists: Iterable[str]) -> list[str]:
    """Flatten, normalise and de-duplicate scope rules preserving order."""
    out: list[str] = []
    seen: set[str] = set()
    for items in lists:
        if not items:
            continue
        for item in items:
            if not isinstance(item, str):
                continue
            value = item.strip().lower()
            if not value or value in seen:
                continue
            seen.add(value)
            out.append(value)
    return out


def scope_rules(db_path: str | None) -> list[str]:
    """Read scope rules from the project database (settings + site_map)."""
    if not db_path:
        return []
    parts: list[list[str]] = []
    conn: sqlite3.Connection | None = None
    try:
        resolved = str(Path(db_path).resolve()).replace("\\", "/")
        uri = "file:" + urllib.parse.quote(resolved, safe="/:") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            row = conn.execute(
                "SELECT value FROM project_settings WHERE key='proxy.scope'"
            ).fetchone()
            if row and row[0]:
                value = json.loads(row[0])
                if isinstance(value, list):
                    parts.append([v for v in value if isinstance(v, str)])
        except (sqlite3.Error, ValueError) as exc:
            logger.debug("mcp.guard: scope setting lookup failed: %s", exc)
        try:
            rows = conn.execute(
                "SELECT DISTINCT host FROM site_map WHERE in_scope = 1"
            ).fetchall()
            parts.append([r[0] for r in rows if r and r[0]])
        except sqlite3.Error as exc:
            logger.debug("mcp.guard: site_map scope lookup failed: %s", exc)
    except (sqlite3.Error, OSError, ValueError) as exc:
        logger.debug("mcp.guard: scope db open failed: %s", exc)
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except (sqlite3.Error, OSError) as exc:
                logger.debug("mcp.guard: connection close failed: %s", exc)
    return merge_scope(*parts)


def host_allowed(host: str, scope: list[str]) -> bool:
    """Whether *host* matches any rule in *scope* (empty scope denies all)."""
    if not scope:
        return False
    h = (host or "").lower().rstrip(".")
    if not h:
        return False
    for rule in scope:
        r = (rule or "").lower()
        if not r:
            continue
        if r == h:
            return True
        if r.startswith("*."):
            base = r[2:]
            if h == base or h.endswith(r[1:]):
                return True
    return False


def exact_scope_match(host: str, scope: list[str]) -> bool:
    """Whether *host* is an exact (non-wildcard) rule in *scope*."""
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return False
    for rule in scope or []:
        r = (rule or "").strip().lower()
        if not r or r.startswith("*."):
            continue
        if r == h:
            return True
    return False


def check_scope(
    tool: str,
    host: str,
    scope: list[str],
    unsafe_any_host: bool = False,
) -> dict[str, Any] | None:
    """Return an error dict when *host* is outside scope, else None."""
    if unsafe_any_host:
        return None
    if not host:
        return {"error": "bad_target", "tool": tool}
    if host_allowed(host, scope):
        return None
    return {
        "error": "scope_denied",
        "host": host,
        "tool": tool,
        "hint": (
            "add the host to the project scope (Target screen) "
            "or start the server with --unsafe-any-host"
        ),
    }


# ---------------------------------------------------------------------------
# IP denylist
# ---------------------------------------------------------------------------

_DENIED = [
    ipaddress.ip_network(net)
    for net in (
        "127.0.0.0/8",
        "::1/128",
        "169.254.0.0/16",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "0.0.0.0/8",
        "224.0.0.0/4",
        "fe80::/10",
        "fc00::/7",
    )
]


def is_denied_ip(ip: str) -> bool:
    """Whether *ip* falls into a denied (loopback/private/link-local) range."""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    for net in _DENIED:
        if addr.version == net.version and addr in net:
            return True
    return False


def resolve_ips(
    host: str,
    resolver: Callable[..., Any] | None = None,
) -> list[str]:
    """Resolve *host* to a sorted list of unique IP strings ([] on failure)."""
    fn = resolver or socket.getaddrinfo
    try:
        infos = fn(host, None)
    except (OSError, UnicodeError, ValueError):
        return []
    ips: set[str] = set()
    try:
        for info in infos:
            try:
                ip = str(info[4][0])
            except (IndexError, TypeError):
                continue
            if ip:
                ips.add(ip)
    except (OSError, UnicodeError, ValueError):
        return []
    return sorted(ips)


def check_target_ips(
    host: str,
    resolver: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """Return an error dict when *host* fails to resolve or maps to denied IPs."""
    ips = resolve_ips(host, resolver)
    if not ips:
        return {"error": "target_unresolved", "host": host}
    denied = [ip for ip in ips if is_denied_ip(ip)]
    if denied:
        return {"error": "target_ip_denied", "host": host, "ips": denied}
    return None


# ---------------------------------------------------------------------------
# Clamping
# ---------------------------------------------------------------------------

_INT_LIMITS: dict[str, dict[str, tuple[int, int, int]]] = {
    "scan_start": {"threads": (1, 10, 5), "max_pages": (1, 200, 100)},
    "intruder_start": {"threads": (1, 10, 5), "delay_ms": (100, 60000, 100)},
    "spider_crawl": {
        "max_depth": (1, 3, 3),
        "max_pages": (1, 200, 100),
        "concurrency": (1, 10, 5),
    },
    "findings_list": {"limit": (1, 50, 20), "offset": (0, 10**9, 0)},
    "proxy_history": {"limit": (1, 50, 20), "offset": (0, 10**9, 0)},
    "intruder_results": {"limit": (1, 50, 20), "offset": (0, 10**9, 0)},
    "repeater_history": {"limit": (1, 50, 50)},
    "proxy_intercept_list": {"limit": (1, 50, 50)},
    "docs_search": {"limit": (1, 20, 8)},
    "docs_read": {"offset": (0, 10**9, 0), "max_chars": (200, 8000, 4000)},
    "comparer_diff": {},
}

_FLOAT_LIMITS: dict[str, dict[str, tuple[float, float, float]]] = {
    "scan_start": {"delay_sec": (0.1, 60.0, 0.2), "max_rps": (0.0, 5.0, 5.0)},
    "intruder_start": {},
}


def _clamp_int(value: int, lo: int, hi: int) -> int:
    """Clamp an integer into [lo, hi] using the shared helper when present."""
    if _external_clamp is not None:
        try:
            result = _external_clamp(value, lo, hi)
            if isinstance(result, int):
                return max(lo, min(hi, result))
        except (TypeError, ValueError):
            pass
    return max(lo, min(hi, value))


def _clamp_float(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def clamp_args(tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Clamp known numeric arguments of *tool*; return (new_args, clamped)."""
    out: dict[str, Any] = dict(args or {})
    clamped: dict[str, Any] = {}
    for key, (lo, hi, default) in _INT_LIMITS.get(tool, {}).items():
        if key not in out:
            continue
        original = out[key]
        try:
            value = int(original)
        except (TypeError, ValueError):
            value = default
        new = _clamp_int(value, lo, hi)
        out[key] = new
        if new != original:
            clamped[key] = {"from": original, "to": new}
    for key, (lo_f, hi_f, default_f) in _FLOAT_LIMITS.get(tool, {}).items():
        if key not in out:
            continue
        original = out[key]
        try:
            value_f = float(original)
        except (TypeError, ValueError):
            value_f = default_f
        new_f = _clamp_float(value_f, lo_f, hi_f)
        out[key] = new_f
        if new_f != original:
            clamped[key] = {"from": original, "to": new_f}
    return out, clamped


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------

DEFAULT_RATE: dict[str, tuple[int, int]] = {
    "scan_start": (1, 60),
    "intruder_start": (1, 60),
    "spider_crawl": (6, 60),
    "repeater_send": (30, 60),
    "proxy_intercept_forward": (30, 60),
    "proxy_intercept_drop": (30, 60),
    "proxy_start": (1, 60),
    "proxy_stop": (6, 60),
    "proxy_intercept_set": (10, 60),
    "proxy_match_replace": (10, 60),
    "intruder_control": (10, 60),
    "scan_stop": (10, 60),
    "spider_stop": (10, 60),
    "scan_report": (6, 60),
    "intruder_export": (6, 60),
    "comparer_diff": (30, 60),
    "sequencer_analyze": (30, 60),
    "decoder_op": (120, 60),
    "oast_token": (6, 60),
    "oast_interactions": (30, 60),
}


def rate_for(tool: str) -> tuple[int, int]:
    """Return (limit, window_seconds) for *tool*."""
    return DEFAULT_RATE.get(tool, (60, 60))


class RateLimiter:
    """Per-tool sliding-window rate limiter (in-process, monotonic clock)."""

    def __init__(self, time_fn: Callable[[], float] = time.monotonic) -> None:
        self._time_fn = time_fn
        self._calls: dict[str, deque[float]] = {}

    def check(self, tool: str) -> dict[str, Any] | None:
        limit, window = rate_for(tool)
        now = self._time_fn()
        dq = self._calls.setdefault(tool, deque())
        while dq and dq[0] <= now - window:
            dq.popleft()
        if len(dq) >= limit:
            retry_ms = int((dq[0] + window - now) * 1000) + 1
            return {
                "error": "rate_limited",
                "tool": tool,
                "retry_after_ms": retry_ms,
            }
        dq.append(now)
        return None

    def reset(self) -> None:
        self._calls.clear()


LIMITER = RateLimiter()
