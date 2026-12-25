"""Regression tests for XSS error-page reflection rejection (QA NO-GO 2026-12-25).

A page can echo an SQL/stack diagnostic next to a genuine HTML reflection
(e.g. the reflected query appears in a normal <p> and a trailing diagnostic
block repeats it with "SQL syntax"). The scanner must accept the reflection in
the normal HTML while still rejecting markers that appear only inside the
error-signature region (SQLite/stack-trace error pages).
"""

from __future__ import annotations

import types
from urllib.parse import quote

import pytest

pytest.importorskip("pentool.modules.scanner", reason="PRO scanner overlay not checked out")

from pentool.modules.scanner.checks.xss import XSSCheck, _is_error_reflection
from pentool.utils.parser import ParsedRequest, ParsedResponse

_PAYLOAD = "<img src=x onerror=alert('xsspwn12345678')>"
_MARKER = "xsspwn12345678"


def _request():
    return ParsedRequest(
        method="GET",
        url="http://127.0.0.1:8080/?q=1",
        headers={"Host": "127.0.0.1:8080"},
        body="",
    )


def _response(body: str) -> ParsedResponse:
    return ParsedResponse(
        status=200,
        reason="OK",
        headers={"Content-Type": "text/html; charset=utf-8"},
        body=body,
    )


@pytest.mark.asyncio
async def test_xss_finding_kept_when_marker_reflected_in_normal_html_next_to_sql_error():
    body = (
        "<html><body>"
        f"<p>Results for: {_PAYLOAD}</p>"
        f"<div>You have an error in your SQL syntax near '{_PAYLOAD}'</div>"
        "</body></html>"
    )
    assert _is_error_reflection(body, _MARKER) is False
    mutated = ParsedRequest(
        method="GET",
        url=f"http://127.0.0.1:8080/?q={quote(_PAYLOAD)}",
        headers={"Host": "127.0.0.1:8080"},
        body="",
    )
    finding = await XSSCheck().analyze(
        _request(), mutated, types.SimpleNamespace(kind="query", name="q"), _PAYLOAD, _response(body)
    )
    assert finding is not None
    assert finding.type == "xss"


@pytest.mark.asyncio
async def test_xss_rejects_marker_only_inside_sqlite_error_element():
    body = f"<html><body><div>SQLITE_ERROR: no such column: {_PAYLOAD}</div></body></html>"
    assert _is_error_reflection(body, _MARKER) is True
    mutated = ParsedRequest(
        method="GET",
        url=f"http://127.0.0.1:8080/?q={quote(_PAYLOAD)}",
        headers={"Host": "127.0.0.1:8080"},
        body="",
    )
    finding = await XSSCheck().analyze(
        _request(), mutated, types.SimpleNamespace(kind="query", name="q"), _PAYLOAD, _response(body)
    )
    assert finding is None


@pytest.mark.asyncio
async def test_xss_rejects_marker_only_inside_plain_stack_trace():
    body = f"Traceback (most recent call last):\n  File x, line 1\nValueError: {_PAYLOAD}\n"
    assert _is_error_reflection(body, _MARKER) is True
    mutated = ParsedRequest(
        method="GET",
        url=f"http://127.0.0.1:8080/?q={quote(_PAYLOAD)}",
        headers={"Host": "127.0.0.1:8080"},
        body="",
    )
    finding = await XSSCheck().analyze(
        _request(), mutated, types.SimpleNamespace(kind="query", name="q"), _PAYLOAD,
        ParsedResponse(status=200, reason="OK", headers={"Content-Type": "text/plain"}, body=body),
    )
    assert finding is None


@pytest.mark.asyncio
async def test_xss_normal_reflection_without_error_still_reported():
    body = f"<html><body><p>Results for: {_PAYLOAD}</p></body></html>"
    assert _is_error_reflection(body, _MARKER) is False
    mutated = ParsedRequest(
        method="GET",
        url=f"http://127.0.0.1:8080/?q={quote(_PAYLOAD)}",
        headers={"Host": "127.0.0.1:8080"},
        body="",
    )
    finding = await XSSCheck().analyze(
        _request(), mutated, types.SimpleNamespace(kind="query", name="q"), _PAYLOAD, _response(body)
    )
    assert finding is not None
    assert finding.type == "xss"
