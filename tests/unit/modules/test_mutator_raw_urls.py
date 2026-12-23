"""Tests: RequestMutator raw URL payloads in query/body (OOB SSRF capture URLs)."""

from __future__ import annotations

from urllib.parse import quote_plus

from pentool.modules.scanner.mutator import InjectionPoint, RequestMutator

_OAST = "https://collab.pentool.pro/api/collab/oast/c/" + "e" * 32 + "?p=ssrf"


def test_get_query_keeps_url_payload_raw_and_encodes_others() -> None:
    mutator = RequestMutator()
    point = InjectionPoint(kind="get", name="url", original_value="http://internal")
    req = mutator.mutate(
        _req("https://example.test/?url=http://internal&q=a%20b"),
        point,
        _OAST,
    )
    assert req.url == f"https://example.test/?url={_OAST}&q=a+b"


def test_get_query_encodes_normal_payloads() -> None:
    mutator = RequestMutator()
    point = InjectionPoint(kind="get", name="q", original_value="hello")
    payload = '"><script>alert(1)</script>'
    req = mutator.mutate(_req("https://example.test/?q=hello&x=1"), point, payload)
    assert payload not in req.url
    assert f"q={quote_plus(payload)}&x=1" in req.url


def test_post_body_keeps_url_payload_raw_and_encodes_others() -> None:
    mutator = RequestMutator()
    point = InjectionPoint(kind="post", name="url", original_value="http://internal")
    req = mutator.mutate(
        _req(
            "https://example.test/submit",
            method="POST",
            body="url=http%3A%2F%2Finternal&x=1",
        ),
        point,
        _OAST,
    )
    assert req.body == f"url={_OAST}&x=1"


def test_post_body_encodes_normal_payloads() -> None:
    mutator = RequestMutator()
    point = InjectionPoint(kind="post", name="q", original_value="hello")
    payload = "<script>alert(1)</script>"
    req = mutator.mutate(
        _req("https://example.test/submit", method="POST", body="q=hello&x=1"),
        point,
        payload,
    )
    assert payload not in req.body
    assert f"q={quote_plus(payload)}&x=1" in req.body


def test_non_http_scheme_payloads_stay_encoded() -> None:
    mutator = RequestMutator()
    point = InjectionPoint(kind="get", name="file", original_value="x")
    payload = "php://filter/convert.base64-encode/resource=index.php"
    req = mutator.mutate(_req("https://example.test/?file=x"), point, payload)
    assert payload not in req.url
    assert "php%3A%2F%2Ffilter" in req.url


def _req(url: str, *, method: str = "GET", body: str = ""):
    from pentool.utils.parser import ParsedRequest

    return ParsedRequest(method=method, url=url, headers={}, body=body)
