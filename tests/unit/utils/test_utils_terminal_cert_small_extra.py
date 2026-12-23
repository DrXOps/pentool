"""Unit tests: remaining terminal_opacity, cert, coder and scope branches.

No real subprocess/ctypes calls: terminal commands and Win32 APIs are faked;
cert disk-cache tests use tmp_path and a fake x509 loader.
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from pentool.utils import cert as cert_mod
from pentool.utils import coder, scope
from pentool.utils import terminal_opacity as to

# ── terminal_opacity ──────────────────────────────────────────────────────────


def _clean_env(monkeypatch):
    for key in (
        "KITTY_WINDOW_ID",
        "KITTY_LISTEN_ON",
        "TMUX",
        "TERM_PROGRAM",
        "WT_SESSION",
        "TERMINAL",
        "TERMINAL_EMULATOR",
        "TERM",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(to.shutil, "which", lambda name: "/usr/bin/kitten")
    monkeypatch.setattr(to.sys, "platform", "linux")
    to.detect_terminal(force=True)


def test_kitty_in_tmux_and_supports_window_opacity(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    monkeypatch.setenv("KITTY_LISTEN_ON", "unix:/tmp/s")
    monkeypatch.setenv("TMUX", "/tmp/tmux,1,0")
    info = to.detect_terminal(force=True)
    assert info.kind == "kitty"
    assert info.in_tmux is True
    assert info.remote_enabled is True
    assert "tmux" in info.reason
    assert to.supports_window_opacity() is True

    _clean_env(monkeypatch)
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    info2 = to.detect_terminal(force=True)
    assert info2.remote_enabled is False
    assert to.supports_window_opacity() is False


def test_run_helper_success_and_errors(monkeypatch):
    calls = []

    class _Proc:
        def __init__(self, code, out, err):
            self.returncode, self.stdout, self.stderr = code, out, err

    def _fake_run(argv, capture_output=True, text=True, timeout=3.0):
        calls.append((argv, timeout))
        return _Proc(0, "out", "err")

    monkeypatch.setattr(to.subprocess, "run", _fake_run)
    assert to._run(["echo", "x"], timeout=1.5) == (0, "out", "err")
    assert calls == [(["echo", "x"], 1.5)]

    def _raise_os(argv, **kwargs):
        raise OSError("missing binary")

    monkeypatch.setattr(to.subprocess, "run", _raise_os)
    code, out, err = to._run(["missing"])
    assert code == 1
    assert out == ""
    assert "missing binary" in err

    def _timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=3.0)

    monkeypatch.setattr(to.subprocess, "run", _timeout)
    code2, out2, err2 = to._run(["slow"])
    assert code2 == 1
    assert out2 == ""
    assert "timed out" in err2


def test_set_window_opacity_terminal_statuses(monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    info = to.detect_terminal(force=True)
    assert info.kind == "non_interactive"
    result = to.set_window_opacity(0.5)
    assert result.status == "unsupported"
    assert result.terminal == "non_interactive"

    _clean_env(monkeypatch)
    monkeypatch.setenv("TERM_PROGRAM", "iTerm.app")
    to.detect_terminal(force=True)
    result2 = to.set_window_opacity(0.5)
    assert result2.status == "not_enabled"
    assert result2.terminal == "iterm2"

    _clean_env(monkeypatch)
    monkeypatch.setenv("TERM", "xterm")
    info3 = to.detect_terminal(force=True)
    assert info3.kind == "unknown"
    result3 = to.set_window_opacity(0.5)
    assert result3.status == "unsupported"
    assert result3.terminal == "unknown"


def test_win32_alpha_failure_reports_error(monkeypatch):
    import ctypes

    class _Dll:
        def __init__(self, funcs):
            self._funcs = funcs

        def __getattr__(self, name):
            if name not in self._funcs:
                raise AttributeError(name)
            return self._funcs[name]

    kernel32 = _Dll({"GetConsoleWindow": lambda: 0x1111})
    user32 = _Dll(
        {
            "GetWindowLongW": lambda *a: 0,
            "SetWindowLongW": lambda *a: 1,
            "SetLayeredWindowAttributes": lambda *a: 0,
        }
    )
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": kernel32, "user32": user32})(), raising=False)
    result = to._set_win32(0.5)
    assert result.status == "error"
    assert result.applied is False
    assert "SetLayeredWindowAttributes" in result.message


def test_ensure_kitty_prefix_newline_and_apply_bad_value(monkeypatch, tmp_path):
    conf = tmp_path / "kitty.conf"
    conf.write_text("font_size 12", encoding="utf-8")  # no trailing newline
    assert to.ensure_kitty_remote_control(conf) is True
    text = conf.read_text(encoding="utf-8")
    assert text.startswith("font_size 12\nallow_remote_control socket-only\n")

    _clean_env(monkeypatch)
    result = to.apply_on_start("not-a-number", True)
    assert result.status == "error"
    assert result.applied is False
    assert result.terminal == "unknown"


# ── cert disk cache ───────────────────────────────────────────────────────────


class _FakeLoadedCert:
    def __init__(self, expires):
        self.not_valid_after_utc = expires


def test_cert_disk_cache_load_private_key_sep2_and_no_sep(monkeypatch, tmp_path):
    domain = "example.test"
    path = cert_mod._domain_cache_path(domain, str(tmp_path))
    path.parent.mkdir(parents=True, exist_ok=True)
    cert_pem = b"-----BEGIN CERTIFICATE-----\nCERT\n"
    key_pem = b"-----BEGIN PRIVATE KEY-----\nKEY\n"  # pragma: allowlist secret
    path.write_bytes(cert_pem + key_pem)

    expires = datetime.now(timezone.utc) + timedelta(days=60)
    monkeypatch.setattr(cert_mod.x509, "load_pem_x509_certificate", lambda data: _FakeLoadedCert(expires))
    monkeypatch.setattr(cert_mod, "_build_ssl_ctx", lambda c, k: ("ctx", c, k))
    loaded = cert_mod._load_ctx_from_disk(domain, "ca.pem", str(tmp_path))
    assert loaded == ("ctx", cert_pem, key_pem)

    # Neither private-key marker -> treated as unreadable, None.
    path.write_bytes(b"no markers here")
    assert cert_mod._load_ctx_from_disk(domain, "ca.pem", str(tmp_path)) is None
    assert cert_mod._load_ctx_from_disk(domain, "ca.pem", None) is None
    assert cert_mod._load_ctx_from_disk(domain, "ca.pem", str(tmp_path / "missing")) is None


def test_cert_disk_cache_expired_and_corrupt(monkeypatch, tmp_path):
    domain = "expired.test"
    path = cert_mod._domain_cache_path(domain, str(tmp_path))
    path.parent.mkdir(parents=True, exist_ok=True)
    pem = b"-----BEGIN CERTIFICATE-----\nC\n-----BEGIN PRIVATE KEY-----\nK\n"  # pragma: allowlist secret
    path.write_bytes(pem)

    soon = datetime.now(timezone.utc) + timedelta(days=1)
    monkeypatch.setattr(cert_mod.x509, "load_pem_x509_certificate", lambda data: _FakeLoadedCert(soon))
    assert cert_mod._load_ctx_from_disk(domain, "ca.pem", str(tmp_path)) is None
    assert not path.exists()  # expired cache removed

    # Corrupt cert: warning, file unlinked, None returned.
    path.write_bytes(pem)
    monkeypatch.setattr(
        cert_mod.x509,
        "load_pem_x509_certificate",
        lambda data: (_ for _ in ()).throw(ValueError("corrupt pem")),
    )
    assert cert_mod._load_ctx_from_disk(domain, "ca.pem", str(tmp_path)) is None
    assert not path.exists()

    # Corrupt file whose unlink also fails is swallowed.
    path.write_bytes(pem)
    monkeypatch.setattr(
        cert_mod.Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(OSError("locked"))
    )
    assert cert_mod._load_ctx_from_disk(domain, "ca.pem", str(tmp_path)) is None


def test_save_ctx_to_disk_swallows_write_error(monkeypatch, tmp_path):
    monkeypatch.setattr(
        cert_mod.Path,
        "write_bytes",
        lambda self, data: (_ for _ in ()).throw(OSError("disk full")),
    )
    domain = "x.test"
    cert_mod._save_ctx_to_disk(domain, b"cert", b"key", str(tmp_path))
    assert not cert_mod._domain_cache_path(domain, str(tmp_path)).exists()

    cert_mod._save_ctx_to_disk("x.test", b"cert", b"key", None)  # no cert_dir is a no-op
    assert not cert_mod._domain_cache_path(domain, str(tmp_path)).exists()


# ── coder / scope ─────────────────────────────────────────────────────────────


def test_coder_unicode_unescape_invalid_escape():
    assert coder.unicode_unescape("\\u00e9") == "é"
    with pytest.raises(ValueError, match="Invalid unicode escape"):
        coder.unicode_unescape("\\x")


def test_scope_domain_in_scope_branches():
    assert scope.domain_in_scope("", "example.com") is True
    assert scope.domain_in_scope("example.com", "example.com") is True
    assert scope.domain_in_scope("api.example.com", "example.com") is True
    assert scope.domain_in_scope("example.com:443", "example.com") is True
    assert scope.domain_in_scope("evil.test", "example.com") is False
    assert scope.domain_in_scope("api.example.com:8443", "example.com", strip_port=False) is False
