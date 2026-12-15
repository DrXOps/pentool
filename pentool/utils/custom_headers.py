"""Process-wide custom request header for the currently open project.

The value is loaded from the project database (``project_settings``) when a
project is opened and is applied to every request Pentool sends to a target:
``HTTPClient`` (Repeater, Intruder, Scanner, Proxy, auto-scope, auth login) as
well as the few places that talk to aiohttp/Lightpanda/urllib directly.

Why a process-wide module instead of a per-client argument: the call sites that
send requests are many (modules, services, PRO code) and most of them do not
know the project database path at the moment the client is created. Keeping the
current project's header in one place lets a single point (project switch /
Settings save) update every client without threading a parameter through the
whole layer stack.

This module is deliberately dependency-free: ``utils`` must not import
``core``/``services`` (layer rule), so the code that reads the project database
lives in ``pentool.services.custom_header`` and calls ``set_headers`` here.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping

_lock = threading.Lock()
_headers: dict[str, str] = {}


def _clean(headers: Mapping[str, object] | None) -> dict[str, str]:
    """Drop empty/invalid entries; a header with CR/LF would corrupt the wire."""
    result: dict[str, str] = {}
    for name, value in (headers or {}).items():
        clean_name = str(name).strip()
        clean_value = str(value)
        if not clean_name:
            continue
        if any(ch in clean_name for ch in "\r\n:") or any(ch in clean_value for ch in "\r\n"):
            continue
        result[clean_name] = clean_value
    return result


def set_headers(headers: Mapping[str, object] | None) -> None:
    """Replace the active project header set (an empty mapping disables it)."""
    global _headers
    clean = _clean(headers)
    with _lock:
        _headers = clean


def get_headers() -> dict[str, str]:
    """Copy of the currently active custom headers."""
    with _lock:
        return dict(_headers)


def merge_headers(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return *base* with the active custom headers applied on top.

    The custom header wins over a header of the same name already in the request
    or in an auth ``extra_headers`` dict — that is what the user configured it
    for. Order is preserved cheaply: base first, custom last.
    """
    merged: dict[str, str] = dict(base or {})
    merged.update(get_headers())
    return merged


def lightpanda_args(base: Mapping[str, str] | None = None) -> list[str]:
    """``--http-header`` arguments for the Lightpanda CLI (one pair per header)."""
    args: list[str] = []
    for name, value in merge_headers(base).items():
        args.extend(["--http-header", f"{name}: {value}"])
    return args
