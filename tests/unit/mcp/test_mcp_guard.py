"""Unit tests for pentool.mcp.guard (scope, IP denylist, clamping, rate limit)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from pentool.mcp import guard


# --- host_of ---------------------------------------------------------------


def test_host_of_url():
    assert guard.host_of("https://Example.COM:8443/path?q=1") == "example.com"
    assert guard.host_of("  http://example.com/  ") == "example.com"


def test_host_of_raw_http_request():
    raw = "GET /login HTTP/1.1\r\nHost: Target.Example.com\r\nUser-Agent: x\r\n\r\n"
    assert guard.host_of(raw) == "target.example.com"
    raw2 = "POST /a HTTP/1.1\nhost:   api.example.com \n\n"
    assert guard.host_of(raw2) == "api.example.com"


def test_host_of_bare_and_hostport():
    assert guard.host_of("example.com") == "example.com"
    assert guard.host_of("Example.com/foo") == "example.com"
    assert guard.host_of("example.com:8080") == "example.com"
    assert guard.host_of("example.com./x") == "example.com"
    assert guard.host_of("") == ""
    assert guard.host_of("   ") == ""


# --- merge_scope -----------------------------------------------------------


def test_merge_scope_flattens_normalises_and_dedups():
    merged = guard.merge_scope(
        ["Example.com", "*.example.com", "", "  "],
        ["example.com", "API.example.com"],
        [],
    )
    assert merged == ["example.com", "*.example.com", "api.example.com"]


def test_merge_scope_no_args():
    assert guard.merge_scope() == []


# --- host_allowed ----------------------------------------------------------


def test_host_allowed_exact():
    assert guard.host_allowed("example.com", ["example.com"]) is True
    assert guard.host_allowed("EXAMPLE.com", ["example.com"]) is True
    assert guard.host_allowed("other.com", ["example.com"]) is False


def test_host_allowed_wildcard():
    scope = ["*.example.com"]
    assert guard.host_allowed("example.com", scope) is True
    assert guard.host_allowed("api.example.com", scope) is True
    assert guard.host_allowed("a.b.example.com", scope) is True
    assert guard.host_allowed("notexample.com", scope) is False


def test_host_allowed_empty_scope_denies():
    assert guard.host_allowed("example.com", []) is False
    assert guard.host_allowed("", ["example.com"]) is False


# --- check_scope -----------------------------------------------------------


def test_check_scope_allowed():
    assert guard.check_scope("proxy_history", "example.com", ["example.com"]) is None


def test_check_scope_denied_shape():
    err = guard.check_scope("repeater_send", "evil.com", ["example.com"])
    assert err is not None
    assert err["error"] == "scope_denied"
    assert err["host"] == "evil.com"
    assert err["tool"] == "repeater_send"
    assert "hint" in err and "--unsafe-any-host" in err["hint"]


def test_check_scope_bad_target():
    err = guard.check_scope("repeater_send", "", ["example.com"])
    assert err == {"error": "bad_target", "tool": "repeater_send"}


def test_check_scope_unsafe_any_host():
    assert guard.check_scope("x", "evil.com", [], unsafe_any_host=True) is None
    assert guard.check_scope("x", "", [], unsafe_any_host=True) is None


# --- is_denied_ip ----------------------------------------------------------


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.1.1",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
    ],
)
def test_is_denied_ip_true(ip):
    assert guard.is_denied_ip(ip) is True


@pytest.mark.parametrize("ip", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
def test_is_denied_ip_false(ip):
    assert guard.is_denied_ip(ip) is False


def test_is_denied_ip_unparseable():
    assert guard.is_denied_ip("not-an-ip") is False
    assert guard.is_denied_ip("") is False


# --- check_target_ips -----------------------------------------------------


def _fake_resolver(*ips: str):
    def resolver(host, port=None):
        return [(2, 1, 6, "", (ip, 0)) for ip in ips]

    return resolver


def test_check_target_ips_allows_public():
    assert guard.check_target_ips("example.com", _fake_resolver("93.184.216.34")) is None


def test_check_target_ips_denied():
    err = guard.check_target_ips("internal.test", _fake_resolver("127.0.0.1"))
    assert err == {"error": "target_ip_denied", "host": "internal.test", "ips": ["127.0.0.1"]}


def test_check_target_ips_mixed_lists_only_denied():
    err = guard.check_target_ips(
        "mixed.test", _fake_resolver("127.0.0.1", "93.184.216.34")
    )
    assert err is not None
    assert err["error"] == "target_ip_denied"
    assert err["ips"] == ["127.0.0.1"]


def test_check_target_ips_unresolved():
    def failing(host, port=None):
        raise OSError("no such host")

    err = guard.check_target_ips("nope.invalid", failing)
    assert err == {"error": "target_unresolved", "host": "nope.invalid"}


# --- clamp_args ------------------------------------------------------------


def test_clamp_args_threads_99_to_10():
    out, clamped = guard.clamp_args("scan_start", {"threads": 99, "max_pages": 999})
    assert out["threads"] == 10
    assert out["max_pages"] == 200
    assert clamped == {
        "threads": {"from": 99, "to": 10},
        "max_pages": {"from": 999, "to": 200},
    }


def test_clamp_args_delay_ms_0_to_100():
    out, clamped = guard.clamp_args("intruder_start", {"delay_ms": 0})
    assert out["delay_ms"] == 100
    assert clamped == {"delay_ms": {"from": 0, "to": 100}}


def test_clamp_args_in_range_and_unknown_untouched():
    args = {"threads": 5, "unknown": "keep", "max_pages": 50}
    out, clamped = guard.clamp_args("scan_start", args)
    assert out["threads"] == 5
    assert out["max_pages"] == 50
    assert out["unknown"] == "keep"
    assert clamped == {}
    assert "unknown" in out


def test_clamp_args_float_specs():
    out, clamped = guard.clamp_args("scan_start", {"delay_sec": 100.0, "max_rps": 9.5})
    assert out["delay_sec"] == 60.0
    assert out["max_rps"] == 5.0
    assert clamped["delay_sec"] == {"from": 100.0, "to": 60.0}
    assert clamped["max_rps"] == {"from": 9.5, "to": 5.0}


def test_clamp_args_defaults_when_missing_and_bad_value():
    out, clamped = guard.clamp_args("docs_read", {"max_chars": "lots"})
    assert out["max_chars"] == 4000
    assert clamped["max_chars"] == {"from": "lots", "to": 4000}
    out2, clamped2 = guard.clamp_args("comparer_diff", {"left": "a", "right": "b"})
    assert out2 == {"left": "a", "right": "b"}
    assert clamped2 == {}


# --- RateLimiter -----------------------------------------------------------


def test_rate_limiter_two_calls_limit_one():
    clock = {"t": 100.0}
    limiter = guard.RateLimiter(time_fn=lambda: clock["t"])
    assert limiter.check("scan_start") is None
    second = limiter.check("scan_start")
    assert second is not None
    assert second["error"] == "rate_limited"
    assert second["tool"] == "scan_start"
    assert second["retry_after_ms"] > 0


def test_rate_limiter_window_expiry_and_reset():
    clock = {"t": 0.0}
    limiter = guard.RateLimiter(time_fn=lambda: clock["t"])
    assert limiter.check("scan_start") is None
    assert limiter.check("scan_start") is not None
    clock["t"] = 61.0
    assert limiter.check("scan_start") is None
    limiter.reset()
    assert limiter.check("scan_start") is None
    assert guard.rate_for("scan_start") == (1, 60)
    assert guard.rate_for("unknown_tool") == (60, 60)


# --- scope_rules -----------------------------------------------------------

_TMP_DIR = Path(__file__).resolve().parent / "_tmp"


def test_scope_rules_from_sqlite():
    _TMP_DIR.mkdir(parents=True, exist_ok=True)
    db = _TMP_DIR / "guard.db"
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("CREATE TABLE project_settings(key TEXT, value TEXT)")
        conn.execute(
            "INSERT INTO project_settings(key, value) VALUES (?, ?)",
            ("proxy.scope", '["example.com", "*.example.com"]'),
        )
        conn.commit()
    finally:
        conn.close()
    try:
        rules = guard.scope_rules(str(db))
        assert rules == ["example.com", "*.example.com"]
        assert guard.host_allowed("api.example.com", rules) is True
    finally:
        if db.exists():
            db.unlink()
        shutil.rmtree(_TMP_DIR, ignore_errors=True)


def test_scope_rules_no_db_or_missing_file():
    assert guard.scope_rules(None) == []
    assert guard.scope_rules("") == []
    assert guard.scope_rules(str(_TMP_DIR / "does_not_exist.db")) == []
