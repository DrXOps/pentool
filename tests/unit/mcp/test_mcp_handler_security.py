"""Security-gate regression tests for MCP handler modules (B1, B2, B3, B5, B6, B10).

No network and no `tmp_path`; the runtime is a minimal fake exposing only the
attributes the handlers read.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from pentool.mcp.handlers import (
    intruder_tools,
    oast_tools,
    proxy_tools,
    repeater_tools,
    sys_tools,
)


class _FakeRt:
    """Minimal runtime double: closes the coroutine and returns a canned value."""

    def __init__(self, value=None, api=None):
        self.value = value
        self._api = api if api is not None else object()

    def api(self, name):
        return self._api

    def run(self, coro, timeout=30.0):
        close = getattr(coro, "close", None)
        if callable(close):
            close()
        return self.value


class _RunningRt(_FakeRt):
    """Runtime double that actually awaits the coroutine passed to ``run``."""

    def run(self, coro, timeout=30.0):
        return asyncio.run(coro)


# --- B3 repeater_send ------------------------------------------------------


def _repeater_send_schema() -> dict:
    return next(t for t in repeater_tools.TOOLS if t["name"] == "repeater_send")


def test_repeater_send_schema_defaults_follow_redirects_false():
    schema = _repeater_send_schema()
    prop = schema["inputSchema"]["properties"]["follow_redirects"]
    assert prop["default"] is False
    assert "redirects are not followed by default" in schema["description"]


def test_repeater_send_handler_passes_follow_redirects_false(monkeypatch):
    captured: dict = {}

    class FakeService:
        def __init__(self, *args, **kwargs):
            pass

        async def send_request(self, raw_request, tab_name="Tab", follow_redirects=True):
            captured["follow_redirects"] = follow_redirects
            captured["tab_name"] = tab_name
            return (SimpleNamespace(status=200, headers={}, body=b""), 1, None)

    monkeypatch.setattr(repeater_tools, "RepeaterService", FakeService, raising=False)
    raw = "GET / HTTP/1.1\r\nHost: example.com\r\n\r\n"
    result = repeater_tools.HANDLERS["repeater_send"]({"raw_request": raw}, _RunningRt())
    assert result["status"] == 200
    assert captured["follow_redirects"] is False


def test_repeater_send_rejects_duplicate_host_headers():
    raw = "GET / HTTP/1.1\r\nHost: a.example\r\nHost: b.example\r\n\r\n"
    result = repeater_tools.HANDLERS["repeater_send"]({"raw_request": raw}, None)
    assert result == {"error": "ambiguous_host", "hosts": ["a.example", "b.example"]}


def test_repeater_send_rejects_absolute_form_host_mismatch():
    raw = "GET http://a.example/x HTTP/1.1\r\nHost: b.example\r\n\r\n"
    result = repeater_tools.HANDLERS["repeater_send"]({"raw_request": raw}, None)
    assert result["error"] == "ambiguous_host"
    assert set(result["hosts"]) == {"a.example", "b.example"}


def test_repeater_history_bodies_capped_at_2000():
    long_body = "A" * 5000
    entry = {
        "id": 1,
        "tab_name": "mcp",
        "method": "GET",
        "url": "https://example.com/",
        "request_body": long_body,
        "response_status": 200,
        "response_body": long_body,
        "timestamp": None,
        "project_id": None,
    }
    api = SimpleNamespace(get_history=lambda limit: [entry])
    result = repeater_tools.HANDLERS["repeater_history"]({"limit": 5}, _FakeRt([entry], api=api))
    item = result["items"][0]
    assert len(item["request_body"]) == 2000
    assert len(item["response_body"]) == 2000
    assert item["truncated"] is True


# --- B1 proxy_intercept_forward --------------------------------------------


class _ProxyApi:
    def __init__(self):
        self.forwarded: list[tuple[str, str | None]] = []

    def forward(self, req_id, modified_raw=None):
        self.forwarded.append((req_id, modified_raw))


def test_proxy_intercept_forward_rejects_modified_raw_other_host():
    api = _ProxyApi()
    result = proxy_tools.HANDLERS["proxy_intercept_forward"](
        {
            "req_id": "req-1",
            "url": "https://allowed.example/x",
            "modified_raw": "GET / HTTP/1.1\r\nHost: evil.example\r\n\r\n",
        },
        _FakeRt(api=api),
    )
    assert result["error"] == "scope_denied"
    assert result["host"] == "evil.example"
    assert result["tool"] == "proxy_intercept_forward"
    assert api.forwarded == []


def test_proxy_intercept_forward_allows_modified_raw_same_host():
    api = _ProxyApi()
    raw = "GET / HTTP/1.1\r\nHost: allowed.example\r\n\r\n"
    result = proxy_tools.HANDLERS["proxy_intercept_forward"](
        {"req_id": "req-1", "url": "https://allowed.example/x", "modified_raw": raw},
        _FakeRt(api=api),
    )
    assert result == {"forwarded": True}
    assert api.forwarded == [("req-1", raw)]


def test_proxy_intercept_forward_rejects_oversized_modified_raw():
    big = "A" * 32769
    result = proxy_tools.HANDLERS["proxy_intercept_forward"](
        {"req_id": "req-1", "url": "https://allowed.example/x", "modified_raw": big},
        _FakeRt(api=_ProxyApi()),
    )
    assert result == {"error": "modified_raw_too_large"}


def test_proxy_request_get_bodies_capped_at_2000(monkeypatch):
    long_body = "B" * 5000
    entry = {"id": 1, "request_body": long_body, "response_body": long_body, "status": 200}
    result = proxy_tools._sanitize_entry(entry)
    assert len(result["request_body"]) == 2000
    assert len(result["response_body"]) == 2000
    assert result["truncated"] is True
    assert result["status"] == 200


# --- B2 intruder_start -----------------------------------------------------


def test_intruder_start_target_optional_in_schema():
    tool = next(t for t in intruder_tools.TOOLS if t["name"] == "intruder_start")
    assert "target" not in tool["inputSchema"].get("required", [])
    assert "template" in tool["inputSchema"]["required"]
    assert "deprecated, ignored" in tool["inputSchema"]["properties"]["target"]["description"]


def test_intruder_start_rejects_ambiguous_template_host():
    result = intruder_tools.HANDLERS["intruder_start"](
        {
            "template": "GET / HTTP/1.1\r\nHost: a.example\r\nHost: b.example\r\n\r\n",
            "attack_type": "sniper",
            "payload_sets": [["1"]],
        },
        None,
    )
    assert result == {"error": "ambiguous_host", "hosts": ["a.example", "b.example"]}


def test_intruder_start_rejects_target_mismatch():
    result = intruder_tools.HANDLERS["intruder_start"](
        {
            "target": "https://allowed.example/",
            "template": "GET / HTTP/1.1\r\nHost: evil.example\r\n\r\n",
            "attack_type": "sniper",
            "payload_sets": [["1"]],
        },
        None,
    )
    assert result == {
        "error": "target_mismatch",
        "target_host": "allowed.example",
        "template_host": "evil.example",
    }


# --- B10 oast_interactions -------------------------------------------------


def test_oast_interactions_is_active():
    assert "oast_interactions" in oast_tools.ACTIVE_TOOLS
    tool = next(t for t in oast_tools.TOOLS if t["name"] == "oast_interactions")
    assert "Active tool" in tool["description"]


# --- B6 generic error messages ---------------------------------------------


def test_decoder_op_failure_is_generic(monkeypatch):
    def _boom(_op, _text):
        raise RuntimeError("secret-internal-detail")

    monkeypatch.setattr(sys_tools.decoder, "encode_op", _boom)
    result = sys_tools.HANDLERS["decoder_op"](
        {"op": "Base64 Encode", "text": "x", "direction": "encode"}, None
    )
    assert result == {"error": "decoder_op_failed"}
    assert "secret-internal-detail" not in str(result)
    assert "RuntimeError" not in str(result)


def test_decoder_op_unknown_operation_is_generic():
    result = sys_tools.HANDLERS["decoder_op"](
        {"op": "No Such Operation", "text": "x", "direction": "encode"}, None
    )
    assert result == {"error": "decoder_op_failed"}


def test_comparer_diff_failure_is_generic(monkeypatch):
    def _boom(_left, _right):
        raise ValueError("boom-secret")

    monkeypatch.setattr(sys_tools.comparer, "compare", _boom)
    result = sys_tools.HANDLERS["comparer_diff"]({"left": "a", "right": "b"}, None)
    assert result == {
        "error": "comparer_diff_failed",
        "stats": {},
        "lines": [],
        "total": 0,
    }
    assert "boom-secret" not in str(result)


def test_config_get_still_echoes_agent_supplied_key():
    result = sys_tools.HANDLERS["config_get"]({"keys": ["api_key"]}, None)
    assert result["error"] == "config_key_not_allowed: api_key"
