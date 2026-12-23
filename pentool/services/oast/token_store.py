"""Persistent cache for the Pentool OAST collaborator token (D1).

The token is a per-licence/per-machine secret: it lives in a small JSON state
file (0600) outside the project DB and config.yaml. The scanner reads the cache
synchronously (no network in the sync path); the Collab tab fills it via
``ensure_token``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from pentool.core.license import get_session_license
from pentool.services.oast.client import DEFAULT_ENDPOINT, OastClient, OastError

logger = logging.getLogger(__name__)

CACHE_ENV = "PENTOOL_OAST_CACHE"
ENDPOINT_ENV = "PENTOOL_OAST_ENDPOINT"


@dataclass
class OastToken:
    """Cached OAST capture token and its capture URL/base."""

    token: str
    url: str
    base: str
    licence_hash: str = ""
    fetched_at: float = 0.0
    last_id: int = 0


def _cache_path() -> Path:
    override = os.environ.get(CACHE_ENV)
    if override:
        return Path(override)
    return Path.home() / ".config" / "pentool" / "oast_cache.json"


def _licence_hash(licence_key: str) -> str:
    return hashlib.sha256(licence_key.encode("utf-8")).hexdigest()[:16]


def _current_licence_key() -> str:
    try:
        info = get_session_license()
        return str(getattr(info, "license_key", "") or "")
    except Exception:  # noqa: BLE001 - licence lookup must never break the cache read
        logger.debug("oast token_store: session licence unavailable", exc_info=True)
        return ""


def _resolve_endpoint(endpoint: str | None = None) -> str:
    value = endpoint or os.environ.get(ENDPOINT_ENV) or DEFAULT_ENDPOINT
    return str(value).rstrip("/")


def _read_raw() -> dict | None:
    path = _cache_path()
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug("oast token_store: cache unreadable: %s", exc)
        return None
    if not isinstance(data, dict):
        logger.debug("oast token_store: cache is not a JSON object")
        return None
    return data


def read_cache() -> OastToken | None:
    """Return the cached token when it belongs to the current licence key."""
    licence_key = _current_licence_key()
    if not licence_key:
        return None
    data = _read_raw()
    if data is None:
        return None
    if str(data.get("licence_hash") or "") != _licence_hash(licence_key):
        return None
    token = str(data.get("token") or "")
    url = str(data.get("url") or "")
    if not token or not url:
        return None
    base = str(data.get("base") or DEFAULT_ENDPOINT).rstrip("/")
    try:
        fetched_at = float(data.get("fetched_at") or 0.0)
    except (TypeError, ValueError):
        fetched_at = 0.0
    try:
        last_id = max(0, int(data.get("last_id") or 0))
    except (TypeError, ValueError):
        last_id = 0
    return OastToken(
        token=token,
        url=url,
        base=base,
        licence_hash=str(data.get("licence_hash") or ""),
        fetched_at=fetched_at,
        last_id=last_id,
    )


def _write_payload(payload: dict) -> None:
    path = _cache_path()
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        fd, tmp_name = tempfile.mkstemp(prefix=".oast_cache.", dir=str(path.parent))
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp_name, path)
        tmp_name = None
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError as exc:
        logger.debug("oast token_store: cache write failed: %s", exc)
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _write_cache(licence_key: str, token: str, url: str, base: str) -> None:
    payload = {
        "licence_hash": _licence_hash(licence_key),
        "token": token,
        "url": url,
        "base": base,
        "fetched_at": time.time(),
        "last_id": 0,
    }
    _write_payload(payload)


def store_token(licence_key: str, token: str, url: str, base: str | None = None) -> None:
    """Persist a token obtained via the MCP tool (AC-D1-9)."""
    if token and url:
        _write_cache(licence_key, token, url, _resolve_endpoint(base))


def update_cursor(last_id: int) -> None:
    """Advance the persisted interaction cursor (no-op without a cache file)."""
    if not isinstance(last_id, int) or isinstance(last_id, bool) or last_id < 0:
        return
    data = _read_raw()
    if data is None:
        return
    try:
        old = int(data.get("last_id") or 0)
    except (TypeError, ValueError):
        old = 0
    if old >= last_id:
        return
    data["last_id"] = last_id
    _write_payload(data)


def invalidate() -> None:
    """Delete the cached token (e.g. after a 401/403 or a failed fetch)."""
    path = _cache_path()
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.debug("oast token_store: cache delete failed: %s", exc)


def ensure_token(
    licence_key: str,
    endpoint: str | None = None,
    *,
    force: bool = False,
    ttl_s: float = 86400,
) -> OastToken | None:
    """Return a fresh cached token, fetching one from the worker when needed."""
    key = str(licence_key or "").strip()
    if not key:
        return None
    base = _resolve_endpoint(endpoint)
    expected_hash = _licence_hash(key)
    if not force:
        data = _read_raw()
        if data is not None and str(data.get("licence_hash") or "") == expected_hash:
            token = str(data.get("token") or "")
            url = str(data.get("url") or "")
            try:
                fetched_at = float(data.get("fetched_at") or 0.0)
            except (TypeError, ValueError):
                fetched_at = 0.0
            if token and url and (time.time() - fetched_at) < ttl_s:
                try:
                    last_id = max(0, int(data.get("last_id") or 0))
                except (TypeError, ValueError):
                    last_id = 0
                return OastToken(
                    token=token,
                    url=url,
                    base=str(data.get("base") or base).rstrip("/"),
                    licence_hash=expected_hash,
                    fetched_at=fetched_at,
                    last_id=last_id,
                )

    try:
        info = OastClient(key, endpoint=base).fetch_token()
    except OastError as exc:
        logger.debug("oast token_store: token fetch failed: status=%s code=%s", exc.status, exc.code)
        if exc.status in (401, 403):
            invalidate()
        return None
    except Exception as exc:  # noqa: BLE001 - network/worker failure means no OOB, never crash
        logger.debug("oast token_store: token fetch error: %s", type(exc).__name__)
        return None
    if not isinstance(info, dict):
        return None
    token = str(info.get("token") or "")
    url = str(info.get("url") or "")
    if not token or not url:
        return None
    _write_cache(key, token, url, base)
    return OastToken(token=token, url=url, base=base, licence_hash=expected_hash, fetched_at=time.time())


__all__ = ["OastToken", "ensure_token", "invalidate", "read_cache", "store_token", "update_cursor"]
