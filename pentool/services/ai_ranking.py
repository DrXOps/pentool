"""AI ranking of discovered endpoints — order and explanation, not findings.

P2.1 of the discovery-modernization plan. The service asks the model to order
the endpoints Recon already found (using the URL registry metadata and the
project's confirmed scanner findings as context). It never discovers or
invents URLs: an entry that is not one of the supplied endpoints is dropped.
A failing or absent AI backend yields an empty ranking — the caller keeps the
original order.
"""

from __future__ import annotations

from typing import Any, Callable

from pentool.core.logging import get_logger

logger = get_logger(__name__)

#: The one prompt for ranking (see services/ai/prompts.py).
RANK_PROMPT = "rank_findings"

#: How many endpoints one request may carry: the local model has a small context.
MAX_RANK_CANDIDATES = 80

#: How many confirmed findings are sent as context.
MAX_FINDING_SIGNALS = 50

_PRIORITIES = ("high", "medium", "low")


def _normalise_path(value: Any) -> str:
    path = str(value or "").strip()
    if not path:
        return ""
    return path if path.startswith("/") else "/" + path


def _normalise_host(value: Any) -> str:
    return str(value or "").strip().lower()


def candidate_key(entry: dict) -> tuple[str, str]:
    """Identity of one candidate / ranking entry: (host, path)."""
    return _normalise_host(entry.get("host")), _normalise_path(entry.get("path"))


def parse_ranking(result: Any, candidates: list[dict]) -> list[dict]:
    """Keep only model entries that name a supplied endpoint, in model order.

    Accepts the ``{"items": [...]}`` shape as well as a bare list. Unknown
    hosts/paths, duplicates and invalid priorities are dropped — the ranking
    changes order and explanation, not the set of findings.
    """
    if not result:
        return []
    raw_items = result if isinstance(result, list) else result.get("items", []) if isinstance(result, dict) else []
    if not isinstance(raw_items, list):
        return []

    known: set[tuple[str, str]] = {candidate_key(candidate) for candidate in candidates}
    paths_by_host: dict[str, set[str]] = {}
    for host, path in known:
        paths_by_host.setdefault(host, set()).add(path)
    paths_once: dict[str, list[str]] = {}
    for host, path in sorted(known):
        paths_once.setdefault(path, []).append(host)

    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        path = _normalise_path(item.get("path"))
        if not path:
            continue
        host = _normalise_host(item.get("host"))
        if not host:
            # A missing host is accepted only when the path names one candidate.
            matches = paths_once.get(path, [])
            if len(matches) != 1:
                continue
            host = matches[0]
        key = (host, path)
        if key not in known or key in seen:
            continue
        priority = str(item.get("priority", "") or "").strip().lower()
        if priority not in _PRIORITIES:
            continue
        reason = str(item.get("reason", "") or "").strip()[:300]
        seen.add(key)
        out.append({"host": host, "path": path, "priority": priority, "reason": reason})
    return out


def sort_candidates(candidates: list[dict]) -> list[dict]:
    """Deterministic pre-selection order for a model context capped at N entries.

    Forms and 2xx pages first: those are where scanner findings are more likely
    and the context is limited. The order is stable within each bucket.
    """

    def key(candidate: dict) -> tuple:
        status = candidate.get("status")
        is_ok = isinstance(status, int) and 200 <= status < 400
        return (not bool(candidate.get("has_form")), not is_ok, candidate_key(candidate))

    return sorted(candidates, key=key)


async def rank_findings(
    backend: Any,
    *,
    endpoints: list[dict],
    confirmed_findings: list[dict] | None = None,
    max_candidates: int = MAX_RANK_CANDIDATES,
    on_raw: Callable[[Any], None] | None = None,
) -> list[dict]:
    """Ask the model to rank *endpoints*; return only valid ranked entries.

    `backend` is the active AI backend (``generate(prompt, context)``). Any
    failure degrades to an empty list: ranking is optional.
    """
    candidates = [
        candidate for candidate in (endpoints or []) if candidate_key(candidate)[0] and candidate_key(candidate)[1]
    ]
    if backend is None or not candidates:
        return []
    candidates = sort_candidates(candidates)[: max(1, int(max_candidates))]
    context: dict[str, Any] = {
        "endpoints": [
            {
                "host": candidate_key(candidate)[0],
                "path": candidate_key(candidate)[1],
                "method": str(candidate.get("method") or "GET"),
                "status": candidate.get("status"),
                "size": candidate.get("size"),
                "content_type": str(candidate.get("content_type") or ""),
                "has_form": bool(candidate.get("has_form")),
                "source": str(candidate.get("source") or ""),
            }
            for candidate in candidates
        ],
        "confirmed_findings": list(confirmed_findings or [])[:MAX_FINDING_SIGNALS],
    }
    try:
        result = await backend.generate(RANK_PROMPT, context)
    except Exception:  # noqa: BLE001 — AI is optional, the caller keeps its order
        logger.warning("ai_ranking: LLM call failed", exc_info=True)
        return []
    if on_raw is not None:
        try:
            on_raw(result)
        except Exception:  # noqa: BLE001 — a logging hook must not break the call
            logger.debug("ai_ranking: raw hook failed", exc_info=True)
    return parse_ranking(result, candidates)
