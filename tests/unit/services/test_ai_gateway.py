"""Acceptance tests for the AI façade — release-0.7 §2, item "Tests".

Installed 2026-12-18 from the staged copy in
``pentool/ai/gateway/test_gateway_acceptance.py`` next to the module it pins:

    pentool/services/ai/gateway.py
    tests/unit/services/test_ai_gateway.py

The only change against the staged copy is how the module under test is found:
the staged file loaded ``gateway.py`` from its own directory; in the product
tree the module is imported normally so the tests pin the installed file.

What they pin
-------------
* ``test_no_model_scan_works_as_before`` — with no model artefacts the façade
  reports ``backend='none'``, ``classify()`` returns None and ``generate()``
  returns None. No exception escapes: a scan keeps running exactly as before.
* ``test_ml_does_not_create_findings`` — ``classify()`` cannot create a finding.
  In step 1 it always returns None; the test also asserts the façade exposes no
  write path into the findings table (a structural check, so it stays honest
  after step 2 adds a classifier).
* ``test_state_never_raises`` — a broken/absent config reads as "no AI".
* ``test_ai_off_is_off`` — the default posture: nothing is reported as running.
"""

from __future__ import annotations

import ast
import types
from pathlib import Path

import pytest

from pentool.services.ai import gateway

_GATEWAY_FILE = Path(gateway.__file__)


def _config(**fields):
    return types.SimpleNamespace(**fields)


# ── the two §2 tests, by name ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_no_model_scan_works_as_before() -> None:
    """No model → the façade says so and returns None; nothing raises."""
    facade = gateway.Gateway(_config(ai_enabled=False))

    state = facade.state()

    assert state["backend"] == "none"
    assert state["reason"]
    assert await facade.classify("GET / HTTP/1.1", "HTTP/1.1 200 OK") is None


@pytest.mark.asyncio
async def test_classify_is_none_when_ai_is_enabled_but_nothing_runs() -> None:
    """Enabled, but the backend is not alive → still None, not an exception."""
    facade = gateway.Gateway(_config(ai_enabled=True, ai_mcp_model_path="/nope.gguf"))

    state = facade.state()

    assert state["backend"] == "none"
    assert state["model"] == "/nope.gguf"
    assert await facade.classify("GET / HTTP/1.1", "HTTP/1.1 200 OK") is None


def test_ml_does_not_create_findings() -> None:
    """Structural: the façade has no write path into the findings table.

    Step 1 cannot create a finding because ``classify`` returns None. Step 2
    adds a classifier, so this check must not depend on the return value: it
    asserts that the module contains no call that persists a finding and no SQL
    touching ``vulnerabilities``/``site_map``.
    """
    source = _GATEWAY_FILE.read_text(encoding="utf-8")
    tree = ast.parse(source)

    forbidden_names = {"save_findings", "insert_finding", "add_finding", "persist_finding"}
    called = {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }
    assert not (called & forbidden_names), f"the façade must not persist findings: {called & forbidden_names}"

    lowered = source.lower()
    for table in ("insert into vulnerabilities", "insert into site_map", "update vulnerabilities"):
        assert table not in lowered, f"the façade must not write {table!r}"


# ── invariants ──────────────────────────────────────────────────────────────


def test_state_never_raises() -> None:
    """A missing/broken config must read as 'no AI', not crash a scan."""
    assert gateway.Gateway(None).state()["backend"] in {"none", "model-mcp", "ml"}
    assert gateway.Gateway(types.SimpleNamespace()).state()["backend"] == "none"


def test_ai_off_is_off_by_default() -> None:
    """An empty config object (every field at its default) reports no AI."""
    state = gateway.Gateway(types.SimpleNamespace(ai_enabled=False)).state()
    assert state["backend"] == "none"
    assert state["generator_on"] is False
    assert state["classifier"] is None
    assert state["tier"] is None


def test_state_shape_is_stable() -> None:
    """The dict keys are a contract for the Dashboard, CLI and Agent MCP."""
    assert set(gateway.Gateway(_config(ai_enabled=False)).state()) == {
        "backend",
        "tier",
        "classifier",
        "generator_on",
        "model",
        "reason",
    }


def test_the_facade_imports_no_network_client() -> None:
    """Local-only: no HTTP client may appear in the façade (release-0.7 §2)."""
    source = _GATEWAY_FILE.read_text(encoding="utf-8")
    for banned in ("import aiohttp", "import requests", "import urllib", "from urllib", "import httpx", "openai"):
        assert banned not in source, f"the façade must stay local: found {banned!r}"


def test_get_gateway_is_a_singleton_and_can_be_reset() -> None:
    gateway.reset_gateway()
    first = gateway.get_gateway(_config(ai_enabled=False))
    assert gateway.get_gateway(_config(ai_enabled=False)) is first
    gateway.reset_gateway()
    assert gateway.get_gateway(_config(ai_enabled=False)) is not first
    gateway.reset_gateway()  # leave no cached façade for later tests
