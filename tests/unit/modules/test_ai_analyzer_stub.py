"""Cloud AI path is a stub: no outbound model calls, always local HeuristicScorer."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("pentool.modules.scanner")


def test_get_ai_analyzer_returns_heuristic_even_with_api_key(monkeypatch) -> None:
    monkeypatch.setenv("PENTOOL_AI_KEY", "sk-test-not-a-real-key")
    monkeypatch.delenv("PENTOOL_AI_DISABLED", raising=False)
    from pentool.modules.scanner.ai_analyzer import HeuristicScorer, get_ai_analyzer

    analyzer = get_ai_analyzer()
    assert isinstance(analyzer, HeuristicScorer)


def test_llm_analyzer_call_api_raises_without_network() -> None:
    from pentool.modules.scanner.ai_analyzer import LLMAnalyzer

    analyzer = LLMAnalyzer(api_key="sk-test-not-a-real-key")
    with pytest.raises(RuntimeError, match="cloud AI path disabled"):
        asyncio.run(analyzer._call_api("prompt"))
