"""Certificate Transparency (crt.sh) client.

Fetches certificate transparency logs from crt.sh API and extracts
subdomains for a given domain.

Usage::

    from pentool.utils.certificate_transparency import CertTransparencyClient

    client = CertTransparencyClient()
    subdomains = await client.get_subdomains("example.com")
    # → ["admin.example.com", "api.example.com", ...]
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

CRT_SH_URL = "https://crt.sh/?q=%25.{domain}&output=json"

#: Fallback CT source. crt.sh answers 502 under load and takes >20 s for common
#: domains (measured 2026-12-02: example.com 21.3 s, our timeout was 15 s), while
#: certspotter returns the same `dns_names` in well under two seconds.
CERTSPOTTER_URL = "https://api.certspotter.com/v1/issuances?domain={domain}&include_subdomains=true&expand=dns_names"

#: Statuses worth another attempt: crt.sh is a free, heavily loaded service and answers
#: 502/503/504 under load, 429 when it throttles, 408 on its own slow reads.
_TRANSIENT_STATUSES = frozenset({408, 429, 500, 502, 503, 504})


def _describe(exc: BaseException) -> str:
    """`Type: message` — several HTTP client errors have an empty message."""
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


# Rate-limit: crt.sh has no documented limit but will throttle heavy usage.
# 10 req/min is a safe default for casual use.
MAX_REQUESTS_PER_MINUTE = 10


@dataclass
class CertResult:
    """Result from a crt.sh lookup."""

    domain: str
    subdomains: set[str] = field(default_factory=set)
    error: str | None = None
    cert_count: int = 0


class CertTransparencyClient:
    """Async crt.sh client with rate-limiting and retries.

    Args:
        session: optional shared aiohttp.ClientSession.
        rate_limit: max requests per minute (0 = unlimited).
        retries: number of retries on non-fatal failure.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession | None = None,
        rate_limit: int = MAX_REQUESTS_PER_MINUTE,
        retries: int = 3,
    ) -> None:
        self._session = session
        self._own_session = session is None
        self._rate_limit = rate_limit
        self._retries = retries
        self._last_request_time: float = 0.0
        self._min_interval = 60.0 / rate_limit if rate_limit > 0 else 0.0

    # ── public API ───────────────────────────────────────────────────

    async def get_subdomains(self, domain: str) -> list[str]:
        """Fetch subdomains from crt.sh.

        Returns a sorted deduplicated list of subdomain hostnames.
        Returns an empty list on failure (error is logged).
        """
        result = await self.get_subdomains_detailed(domain)
        return sorted(result.subdomains)

    async def get_subdomains_detailed(self, domain: str) -> CertResult:
        """Fetch subdomains with metadata."""
        result = CertResult(domain=domain)

        for attempt in range(1, self._retries + 1):
            await self._throttle()
            try:
                data = await self._fetch(domain)
                if data is None:
                    result.error = "empty response"
                    return result

                subdomains: set[str] = set()
                for entry in data:
                    result.cert_count += 1
                    name_value = entry.get("name_value", "")
                    if not name_value:
                        continue
                    for name in name_value.split("\n"):
                        cleaned = name.strip().lower()
                        if cleaned and not cleaned.startswith("*."):
                            subdomains.add(cleaned)
                        elif cleaned.startswith("*."):
                            # Wildcard: add the base (e.g. *.example.com → example.com is already the domain)
                            # We still add the bare wildcard target as an implicit host
                            subdomains.add(cleaned[2:])  # "*.admin.example.com" → "admin.example.com"

                # Filter: keep only subdomains that actually belong to the domain
                result.subdomains = {s for s in subdomains if s.endswith(f".{domain}") or s == domain}
                if result.subdomains:
                    return result
                # crt.sh answered but knew nothing: it also does that when it is overloaded
                # (an empty array instead of an error), so the fallback gets a turn.
                logger.info("crt.sh returned no subdomains for %s — trying certspotter", domain)
                break

            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                # A timeout is as transient as a connection error; it used to fall into the
                # generic branch below and killed the lookup on the first attempt.
                logger.warning(
                    "crt.sh attempt %d/%d for %s: %s",
                    attempt,
                    self._retries,
                    domain,
                    _describe(exc),
                )
                if attempt < self._retries:
                    delay = 2.0 * attempt  # 2, 4, 6 seconds
                    logger.debug("retrying crt.sh in %.0fs", delay)
                    await asyncio.sleep(delay)
                else:
                    status = getattr(exc, "status", None)
                    result.error = f"HTTP {status}" if status else _describe(exc)
            except json.JSONDecodeError as exc:
                logger.warning("crt.sh JSON decode error for %s: %s", domain, exc)
                result.error = f"JSON decode: {exc}"
                return result  # no retry for bad JSON
            except Exception as exc:
                # Some client errors carry an empty message; the type name is then the only
                # fact that survives ("crt.sh unexpected error for github.com: ").
                logger.error("crt.sh unexpected error for %s: %s", domain, _describe(exc))
                result.error = _describe(exc)
                return result

        # crt.sh failed (busy, slow, empty): ask the second source before giving up, so a
        # Recon stage does not end with "crt.sh error" while another CT log has the data.
        try:
            await self._throttle()
            fallback = await self._fetch_certspotter(domain)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            logger.warning("certspotter also failed for %s: %s", domain, _describe(exc))
            if not result.error:
                result.error = _describe(exc)
            return result
        except Exception as exc:  # noqa: BLE001 — never lose the crt.sh reason
            logger.debug("certspotter unexpected error for %s: %s", domain, _describe(exc))
            return result
        filtered = {s for s in fallback if s.endswith(f".{domain}") or s == domain}
        if filtered:
            result.subdomains = filtered
            result.error = None
            logger.info("crt.sh failed for %s; %d subdomains came from certspotter", domain, len(filtered))
        else:
            # The second source answered and knows nothing either: this target simply has no
            # CT records (a subdomain of a shared host, for instance). Reporting crt.sh's
            # transport error here made a valid "nothing found" look like a broken client,
            # so the detail goes to the log and the stage reports zero subdomains.
            logger.info("no CT records for %s (crt.sh said: %s)", domain, result.error or "nothing")
            result.error = None
        return result

    async def close(self) -> None:
        """Close the session if we own it."""
        if self._own_session and self._session is not None:
            await self._session.close()
            self._session = None

    # ── internal ─────────────────────────────────────────────────────

    async def _throttle(self) -> None:
        """Rate-limit: wait if we're hitting too fast.

        Awaits ``asyncio.sleep``: with the default limit (10/min) the gap is
        up to 6 seconds, and a blocking ``time.sleep`` here froze the TUI for
        that long on the second crt.sh request of a Recon run.
        """
        if self._min_interval <= 0:
            return
        now = time.monotonic()
        elapsed = now - self._last_request_time
        if elapsed < self._min_interval:
            wait = self._min_interval - elapsed
            logger.debug("crt.sh throttle: waiting %.1fs", wait)
            await asyncio.sleep(wait)
        self._last_request_time = time.monotonic()

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"User-Agent": "pentool-recon/1.0"},
                # 21 s measured for a common domain: 15 s turned a slow answer into a
                # "timeout" error and pushed the stage into the fallback every time.
                timeout=aiohttp.ClientTimeout(total=30),
            )
            self._own_session = True
        return self._session

    async def _fetch_certspotter(self, domain: str) -> set[str]:
        """Subdomains from certspotter — the fast source used when crt.sh is busy.

        Returns an empty set when the service answers but knows nothing (a valid answer),
        and raises on transport errors so the caller can tell the two apart.
        """
        url = CERTSPOTTER_URL.replace("{domain}", domain)
        session = await self._ensure_session()
        async with session.get(url) as resp:
            if resp.status != 200:
                raise aiohttp.ClientResponseError(
                    resp.request_info,
                    resp.history,
                    status=resp.status,
                    message="certspotter error",
                    headers=resp.headers,
                )
            text = await resp.text()
        names: set[str] = set()
        try:
            payload = json.loads(text) if text.strip() else []
        except json.JSONDecodeError as exc:
            logger.warning("certspotter returned non-JSON for %s: %s", domain, exc)
            return names
        for entry in payload if isinstance(payload, list) else []:
            for name in entry.get("dns_names", []) if isinstance(entry, dict) else []:
                cleaned = str(name).strip().lower()
                if cleaned:
                    names.add(cleaned[2:] if cleaned.startswith("*.") else cleaned)
        logger.info("crt.sh fallback: certspotter returned %d names for %s", len(names), domain)
        return names

    async def _fetch(self, domain: str) -> list[dict[str, Any]] | None:
        """Fetch raw JSON from crt.sh."""
        url = CRT_SH_URL.replace("{domain}", domain)
        session = await self._ensure_session()

        async with session.get(url) as resp:
            if resp.status in _TRANSIENT_STATUSES:
                # crt.sh answers 502/503/504 when it is loaded and 429 when it throttles.
                # Returning "no data" here (the old behaviour) turned the first hiccup into
                # "crt.sh error" on the Recon screen with no retry at all; raising a
                # ClientError lets the retry loop below back off and try again.
                logger.debug("crt.sh busy (%d) for %s", resp.status, domain)
                raise aiohttp.ClientResponseError(
                    resp.request_info,
                    resp.history,
                    status=resp.status,
                    message="crt.sh is busy",
                    headers=resp.headers,
                )
            if resp.status != 200:
                logger.warning(
                    "crt.sh HTTP %d for %s",
                    resp.status,
                    domain,
                )
                return None
            text = await resp.text()
            if not text or text.strip() == "[]":
                return []
            # crt.sh returns either a JSON array or (rarely) an error page
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                logger.warning("crt.sh returned non-JSON for %s (head: %s…)", domain, text[:200])
                return None
