"""P2.1: AI ranking of Recon findings — order and explanation, never a verdict.

The model only reorders endpoints that were already found and explains why one
goes first. A URL that was not supplied is dropped, the registry metadata and
the project's confirmed scanner findings are the context, and an absent or
failing AI leaves the original order.
"""

from __future__ import annotations

import json
from pathlib import Path

import aiosqlite
import pytest

from pentool.services.ai_ranking import (
    MAX_RANK_CANDIDATES,
    RANK_PROMPT,
    parse_ranking,
    rank_findings,
)
from pentool.services.finding_signals import load_confirmed_findings


@pytest.fixture
def ai_discovery_runner():
    """PRO-only discovery runner; skip just this test when the module is absent."""
    pytest.importorskip(
        "pentool.modules.ai_discovery.runner",
        reason="pentool.modules.ai_discovery is a PRO-only module absent from this checkout",
    )
    from pentool.modules.ai_discovery.runner import (
        DiscoveryReport,
        EndpointResult,
        rank_report_endpoints,
    )

    return DiscoveryReport, EndpointResult, rank_report_endpoints


class _Backend:
    def __init__(self, result) -> None:  # noqa: ANN001
        self.result = result
        self.calls: list[tuple[str, dict]] = []

    async def generate(self, prompt: str, context: dict):  # noqa: ANN201
        self.calls.append((prompt, context))
        return self.result


def _candidates() -> list[dict]:
    return [
        {"host": "example.com", "path": "/admin", "method": "GET", "status": 200, "has_form": True},
        {"host": "example.com", "path": "/api/users", "method": "GET", "status": 200, "has_form": False},
        {"host": "api.example.com", "path": "/debug", "method": "GET", "status": 403, "has_form": False},
    ]


def test_parse_drops_urls_that_were_not_supplied_and_duplicates() -> None:
    result = {
        "items": [
            {"host": "example.com", "path": "/admin", "priority": "high", "reason": "login form"},
            {"host": "example.com", "path": "/admin", "priority": "low", "reason": "duplicate"},
            {"host": "evil.example", "path": "/made-up", "priority": "high", "reason": "invented"},
            {"host": "example.com", "path": "/api/users", "priority": "urgent", "reason": "bad priority"},
            {"path": "/debug", "priority": "medium", "reason": "no host, unique path"},
        ]
    }

    ranked = parse_ranking(result, _candidates())

    assert [(item["host"], item["path"], item["priority"]) for item in ranked] == [
        ("example.com", "/admin", "high"),
        ("api.example.com", "/debug", "medium"),
    ], "the ranking must not add or duplicate endpoints"
    assert ranked[0]["reason"] == "login form"


def test_parse_accepts_a_bare_list_and_rejects_garbage() -> None:
    ranked = parse_ranking(
        [{"host": "example.com", "path": "admin", "priority": "low", "reason": "x"}],
        _candidates(),
    )
    assert ranked == [{"host": "example.com", "path": "/admin", "priority": "low", "reason": "x"}]
    assert parse_ranking(None, _candidates()) == []
    assert parse_ranking({"raw": "nonsense"}, _candidates()) == []
    assert parse_ranking(["not a dict"], _candidates()) == []


@pytest.mark.asyncio
async def test_rank_findings_sends_registry_context_and_confirmed_findings() -> None:
    backend = _Backend(
        [
            {"host": "example.com", "path": "/admin", "priority": "high", "reason": "form"},
        ]
    )
    signals = [{"host": "example.com", "path": "/admin", "type": "xss", "severity": "high", "parameter": "q"}]

    ranked = await rank_findings(backend, endpoints=_candidates(), confirmed_findings=signals)

    assert backend.calls[0][0] == RANK_PROMPT
    context = backend.calls[0][1]
    assert len(context["endpoints"]) == 3
    assert context["endpoints"][0]["has_form"] is True
    assert context["confirmed_findings"] == signals
    assert [item["path"] for item in ranked] == ["/admin"]


@pytest.mark.asyncio
async def test_a_failing_or_absent_backend_returns_an_empty_ranking() -> None:
    class _Broken:
        async def generate(self, prompt, context):  # noqa: ANN001, ANN202
            raise RuntimeError("model down")

    assert await rank_findings(_Broken(), endpoints=_candidates()) == []
    assert await rank_findings(None, endpoints=_candidates()) == []
    assert await rank_findings(_Backend(None), endpoints=[]) == []


@pytest.mark.asyncio
async def test_the_context_is_capped_and_prefers_forms() -> None:
    endpoints = [
        {"host": "example.com", "path": f"/p{i}", "status": 200, "has_form": i == 50}
        for i in range(MAX_RANK_CANDIDATES + 20)
    ]
    backend = _Backend([])

    await rank_findings(backend, endpoints=endpoints)

    sent = backend.calls[0][1]["endpoints"]
    assert len(sent) == MAX_RANK_CANDIDATES
    assert sent[0]["path"] == "/p50", "a form endpoint must be inside the capped context"


@pytest.mark.asyncio
async def test_runner_applies_priority_only_to_supplied_endpoints(ai_discovery_runner) -> None:
    DiscoveryReport, EndpointResult, rank_report_endpoints = ai_discovery_runner

    report = DiscoveryReport(domain="example.com")
    report.endpoints = [
        EndpointResult(path="/admin", status=200, is_alive=True, host="example.com"),
        EndpointResult(path="/api", status=200, is_alive=True, host="example.com"),
    ]
    backend = _Backend(
        [
            {"host": "example.com", "path": "/api", "priority": "high", "reason": "api"},
            {"host": "example.com", "path": "/invented", "priority": "high", "reason": "nope"},
        ]
    )

    ranked = await rank_report_endpoints(report, backend)

    assert ranked == 1
    assert report.endpoints[1].priority == "high"
    assert report.endpoints[1].priority_reason == "api"
    assert report.endpoints[0].priority == ""
    assert [ep.path for ep in report.endpoints] == ["/admin", "/api"], "no endpoint was added or removed"


@pytest.mark.asyncio
async def test_confirmed_findings_are_the_signal_and_false_positives_are_not(tmp_path: Path) -> None:  # noqa: ANN001
    from pentool.core.db_schema import init_db

    db_path = str(tmp_path / "project.db")
    await init_db(db_path)
    db = await aiosqlite.connect(db_path)
    try:
        await db.execute(
            """INSERT INTO vulnerabilities (type, host, url, severity, parameter, false_positive)
               VALUES ('xss', 'example.com', 'https://example.com/admin?q=1', 'high', 'q', 0)"""
        )
        await db.execute(
            """INSERT INTO vulnerabilities (type, host, url, severity, parameter, false_positive)
               VALUES ('sqli', 'example.com', 'https://example.com/fp', 'high', 'id', 1)"""
        )
        await db.commit()
    finally:
        await db.close()

    signals = await load_confirmed_findings(db_path)

    assert signals == [
        {"host": "example.com", "path": "/admin", "type": "xss", "severity": "high", "parameter": "q"}
    ], "a false positive must not feed the ranking"


@pytest.mark.asyncio
async def test_missing_database_degrades_to_no_signal(tmp_path: Path) -> None:  # noqa: ANN001
    assert await load_confirmed_findings(str(tmp_path / "absent.db")) == []
    assert await load_confirmed_findings("") == []


def test_the_prompt_is_registered() -> None:
    from pentool.services.ai.prompts import REGISTRY

    assert RANK_PROMPT in REGISTRY
    task = REGISTRY[RANK_PROMPT]
    assert "never add" in task.system_prompt.lower()
    assert json.dumps(task.expected_json_schema)
