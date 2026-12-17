"""One AI endpoint service: one prompt, one parse, dedup by the URL registry.

P1.5 of the discovery-modernization plan. Recon, Target and the Scanner AIWorker
used to ask the model with different prompts/parsers, so the same path could be
suggested and probed several times.
"""

from __future__ import annotations

import pytest

from pentool.services.ai_endpoints import (
    ENDPOINT_PROMPT,
    dedupe_candidates,
    parse_candidates,
    suggest_endpoints,
)


class _Backend:
    def __init__(self, result) -> None:  # noqa: ANN001
        self.result = result
        self.calls: list[tuple[str, dict]] = []

    async def generate(self, prompt: str, context: dict):  # noqa: ANN201
        self.calls.append((prompt, context))
        return self.result


def test_parse_accepts_list_dict_items_and_plain_strings() -> None:
    listed = parse_candidates([{"method": "post", "path": "admin"}])
    assert listed[0]["path"] == "/admin"
    assert listed[0]["method"] == "POST"
    wrapped = parse_candidates({"items": [{"path": "/api"}]})
    assert wrapped[0]["path"] == "/api" and wrapped[0]["method"] == "GET"
    assert parse_candidates(["/x", "y"]) == [
        {"method": "GET", "path": "/x"},
        {"method": "GET", "path": "/y"},
    ]
    assert parse_candidates(None) == []
    assert parse_candidates({"raw": "nonsense"}) == []


def test_dedupe_drops_known_urls_and_duplicates_in_the_batch() -> None:
    candidates = [{"path": "/admin"}, {"path": "/api/v1"}, {"path": "/api/v1"}]
    result = dedupe_candidates(
        candidates,
        known_urls={"https://example.com/admin"},
        base_url="https://example.com/",
    )
    assert [c["path"] for c in result] == ["/api/v1"]


@pytest.mark.asyncio
async def test_suggest_endpoints_uses_the_one_prompt_and_hides_known_paths() -> None:
    backend = _Backend(
        [
            {"method": "GET", "path": "/admin", "reason": "admin"},
            {"method": "POST", "path": "/api/login", "reason": "login"},
        ]
    )
    seen_raw: list[object] = []

    result = await suggest_endpoints(
        backend,
        url="https://example.com/",
        tech="php=8.2",
        known_urls={"https://example.com/admin"},
        on_raw=seen_raw.append,
    )

    assert backend.calls, "the backend was not called"
    assert backend.calls[0][0] == ENDPOINT_PROMPT
    assert backend.calls[0][1]["url"] == "https://example.com/"
    assert [c["path"] for c in result] == ["/api/login"], "a known path was suggested again"
    assert len(seen_raw) == 1


@pytest.mark.asyncio
async def test_a_failing_backend_degrades_to_an_empty_list() -> None:
    class _Broken:
        async def generate(self, prompt, context):  # noqa: ANN001, ANN202
            raise RuntimeError("model down")

    assert await suggest_endpoints(_Broken(), url="https://example.com/") == []
    assert await suggest_endpoints(None, url="https://example.com/") == []
