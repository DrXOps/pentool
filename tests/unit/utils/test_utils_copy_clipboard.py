"""Unit tests: utils/copy_as.py — command builders and clipboard backends.

All external boundaries are faked: no real clipboard, no subprocess spawns,
no browser launch. Only the temp-file save touches disk (pytest tmp_path).
"""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

from pentool.utils import copy_as
from pentool.utils.parser import ParsedRequest


def _req(**kwargs) -> ParsedRequest:
    data = {
        "method": "GET",
        "url": "https://example.com/api?x=1",
        "headers": {"Host": "example.com", "User-Agent": "ua"},
        "body": "",
    }
    data.update(kwargs)
    return ParsedRequest(**data)


# ── command builders ──────────────────────────────────────────────────────────


def test_copy_as_curl_get_post_and_skips_hop_headers():
    get = copy_as.copy_as_curl(_req())
    assert get.startswith("curl -i -s -k ")
    assert "-X GET" not in get
    assert "-H 'Host: example.com'" in get
    assert "--data-raw" not in get
    assert get.endswith("'https://example.com/api?x=1'")

    post = copy_as.copy_as_curl(
        _req(
            method="POST",
            headers={"Content-Length": "3", "Connection": "close", "Transfer-Encoding": "chunked", "X-A": "b"},
            body=b"a=1",
        )
    )
    assert "-X POST" in post
    assert "Content-Length" not in post and "Connection" not in post and "Transfer-Encoding" not in post
    assert "--data-raw a=1" in post


def test_copy_as_ffuf_variants():
    plain = copy_as.copy_as_ffuf(_req(headers={"Content-Length": "1", "X-Test": "1"}))
    assert "-u 'https://example.com/api?x=1/FUZZ'" in plain
    assert "-H 'X-Test: 1'" in plain
    assert "Content-Length" not in plain
    assert "-X GET" not in plain

    with_fuzz = copy_as.copy_as_ffuf(_req(url="https://example.com/FUZZ", method="POST", body=b"b=2"))
    assert "-u https://example.com/FUZZ" in with_fuzz
    assert "-X POST" in with_fuzz
    assert "-d b=2" in with_fuzz

    slash = copy_as.copy_as_ffuf(_req(url="https://example.com/"))
    assert "-u https://example.com/FUZZ" in slash


def test_copy_as_sqlmap_body_detection():
    plain = copy_as.copy_as_sqlmap(_req())
    assert plain == "sqlmap -r request.txt --batch --dbs"
    with_data = copy_as.copy_as_sqlmap(_req(body="id=1&x=2"), request_file="req.txt")
    assert with_data == "sqlmap -r req.txt --batch --data 'id=1&x=2' --dbs"
    bytes_body = copy_as.copy_as_sqlmap(_req(body=b"q=abc"))
    assert "--data q=abc" in bytes_body


def test_copy_as_nmap_ports_and_host_fallback():
    assert copy_as.copy_as_nmap(_req(url="https://example.com/x")) == "nmap -sV -sC -p 443 example.com"
    assert copy_as.copy_as_nmap(_req(url="http://example.com/x")) == "nmap -sV -sC -p 80 example.com"
    assert copy_as.copy_as_nmap(_req(url="http://example.com:8080/x")) == "nmap -sV -sC -p 8080 example.com"
    assert copy_as.copy_as_nmap(_req(url="http:///path")) == "nmap -sV -sC -p 80 TARGET"


def test_copy_as_jwt_tool_bearer_cookie_and_missing():
    token = "aaa.bbb.ccc"
    bearer = copy_as.copy_as_jwt_tool(_req(headers={"Authorization": f"Bearer {token}"}))
    assert bearer == f"jwt_tool {token} -t 'https://example.com/api?x=1'"
    lower = copy_as.copy_as_jwt_tool(_req(headers={"authorization": f"bearer {token}"}))
    assert lower.startswith("jwt_tool aaa.bbb.ccc")
    cookie = copy_as.copy_as_jwt_tool(_req(headers={"Cookie": f"a=1; jwt={token}; b=2"}))
    assert cookie.startswith(f"jwt_tool {token}")
    invalid = copy_as.copy_as_jwt_tool(_req(headers={"Authorization": "Bearer not-a-jwt", "Cookie": "a=1"}))
    assert invalid.startswith("# No JWT found in request headers")
    assert "jwt_tool <token> -t https://example.com/api?x=1" in invalid


def test_copy_as_fetch_and_save_request(tmp_path):
    req = _req(
        method="POST",
        headers={"Host": "example.com", "Content-Length": "1", "Connection": "close", "X-A": "b"},
        body=b"a=1",
    )
    fetch = copy_as.copy_as_fetch(req)
    assert fetch.startswith('fetch("https://example.com/api?x=1", {')
    assert '"method": "POST"' in fetch
    assert '"X-A": "b"' in fetch
    assert '"Host"' not in fetch and "Content-Length" not in fetch
    assert '"body": "a=1"' in fetch

    minimal = copy_as.copy_as_fetch(_req(headers={"Host": "example.com"}))
    assert '"headers"' not in minimal
    assert '"body"' not in minimal

    target = tmp_path / "request.txt"
    save_req = _req(method="POST", body=b"hello")
    save_req.http_version = None
    copy_as.save_request_txt(save_req, str(target))
    text = target.read_text(encoding="utf-8")
    assert text.startswith("POST /api?x=1 HTTP/1.1\n")
    assert "Host: example.com\n" in text
    assert text.endswith("\n\nhello")

    target2 = tmp_path / "get.txt"
    copy_as.save_request_txt(_req(headers={"Host": "example.com"}, url="https://example.com/", body=""), str(target2))
    text2 = target2.read_text(encoding="utf-8")
    assert text2.startswith("GET / HTTP/1.1\n")
    assert not text2.endswith("hello")


def test_open_in_browser(monkeypatch):
    called = []
    monkeypatch.setattr("webbrowser.open", lambda url: called.append(url) or True)
    assert copy_as.open_in_browser("https://a.test") is True
    assert called == ["https://a.test"]

    monkeypatch.setattr("webbrowser.open", lambda url: (_ for _ in ()).throw(RuntimeError("no browser")))
    assert copy_as.open_in_browser("https://a.test") is False


def test_extract_url_from_raw_branches():
    assert copy_as.extract_url_from_raw("") == ""
    assert copy_as.extract_url_from_raw("GET") == ""
    assert copy_as.extract_url_from_raw("https://direct.test/path HTTP/1.1") == "https://direct.test/path"
    assert copy_as.extract_url_from_raw("GET /x HTTP/1.1\r\nHost: a.test\r\n\r\n") == "https://a.test/x"
    assert copy_as.extract_url_from_raw("GET /x HTTP/1.1\nHost: a.test\nX-Forwarded-Proto: http\n\n") == (
        "http://a.test/x"
    )
    assert copy_as.extract_url_from_raw("GET / HTTP/1.1\r\nHost: a.test:80\r\n\r\n") == "http://a.test:80/"
    assert copy_as.extract_url_from_raw("GET / HTTP/1.1\r\nHost: a.test:443\r\n\r\n") == "https://a.test/"
    assert copy_as.extract_url_from_raw("GET /only-path HTTP/1.1\r\n\r\n") == "/only-path"
    assert copy_as.extract_url_from_raw("GET / HTTP/1.1\r\nHost: a.test\r\n\nHost: ignored\r\n") == ("https://a.test/")


# ── executable / platform helpers ─────────────────────────────────────────────


def test_find_executable_and_platform_helpers(monkeypatch, tmp_path):
    monkeypatch.setattr(copy_as.shutil, "which", lambda name: f"/usr/bin/{name}" if name == "xclip" else None)
    assert copy_as._find_executable("xclip") == "/usr/bin/xclip"
    assert copy_as._find_executable("missing") is None

    fake_bin = tmp_path / "tool"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(copy_as.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        copy_as.os, "path", types.SimpleNamespace(join=lambda d, n: str(fake_bin), isfile=lambda p: True)
    )
    monkeypatch.setattr(copy_as.os, "access", lambda p, mode: True)
    assert copy_as._find_executable("tool") == str(fake_bin)

    monkeypatch.setattr(copy_as.os, "environ", {"DISPLAY": ":0"})
    assert copy_as._x11_display_ok() is True
    monkeypatch.setattr(copy_as.os, "environ", {})
    assert copy_as._x11_display_ok() is False

    monkeypatch.setattr(copy_as.os, "environ", {"WSL_DISTRO_NAME": "Ubuntu"})
    assert copy_as._is_wsl() is True
    monkeypatch.setattr(copy_as.os, "environ", {})
    monkeypatch.setattr(Path, "read_text", lambda self, encoding=None: "Linux version Microsoft")
    assert copy_as._is_wsl() is True
    monkeypatch.setattr(Path, "read_text", lambda self, encoding=None: (_ for _ in ()).throw(OSError("no proc")))
    assert copy_as._is_wsl() is False


def test_wsl_copy_and_paste_helpers(monkeypatch):
    runs = []

    def _fake_run(cmd, **kwargs):
        runs.append((cmd, kwargs))
        return types.SimpleNamespace(returncode=0, stdout="winclip\r\n".encode())

    monkeypatch.setattr(copy_as, "_find_executable", lambda name: f"/usr/bin/{name}" if name == "clip.exe" else None)
    monkeypatch.setattr(copy_as.subprocess, "run", _fake_run)
    assert copy_as._copy_via_wsl("hi") is True
    assert runs[-1][0] == ["/usr/bin/clip.exe"]
    assert runs[-1][1]["input"] == "hi".encode("utf-16-le")

    monkeypatch.setattr(copy_as, "_find_executable", lambda name: None)
    monkeypatch.setattr(copy_as.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(returncode=1, stdout=b""))
    assert copy_as._copy_via_wsl("hi") is False
    assert runs[-1][0] == ["/usr/bin/clip.exe"]

    monkeypatch.setattr(copy_as.subprocess, "run", lambda cmd, **kw: (_ for _ in ()).throw(OSError("no interop")))
    assert copy_as._copy_via_wsl("hi") is False

    monkeypatch.setattr(
        copy_as, "_find_executable", lambda name: "/mnt/powershell.exe" if name == "powershell.exe" else None
    )
    monkeypatch.setattr(
        copy_as.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout=b"pasted\r\n")
    )
    assert copy_as._paste_via_wsl() == "pasted"
    monkeypatch.setattr(
        copy_as.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout=b"  \r\n")
    )
    assert copy_as._paste_via_wsl() is None
    monkeypatch.setattr(copy_as.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(returncode=2, stdout=b""))
    assert copy_as._paste_via_wsl() is None
    monkeypatch.setattr(copy_as.subprocess, "run", lambda cmd, **kw: (_ for _ in ()).throw(OSError("boom")))
    assert copy_as._paste_via_wsl() is None


# ── copy_to_clipboard ─────────────────────────────────────────────────────────


class _FakeTk:
    def __init__(self, *, fail_on=None, clipboard="tk-text"):
        self.fail_on = fail_on
        self.clipboard = clipboard
        self.destroyed = False

    def withdraw(self):
        if self.fail_on == "withdraw":
            raise RuntimeError("no display")

    def clipboard_clear(self):
        pass

    def clipboard_append(self, text):
        self.clipboard = text

    def clipboard_get(self):
        if self.fail_on == "get":
            raise RuntimeError("no clipboard")
        return self.clipboard

    def destroy(self):
        self.destroyed = True
        if self.fail_on == "destroy":
            raise RuntimeError("destroy failed")


def _install_tk(monkeypatch, factory):
    mod = types.ModuleType("tkinter")
    mod.Tk = factory
    monkeypatch.setitem(sys.modules, "tkinter", mod)


def _install_pyperclip(monkeypatch, *, copy=None, paste=None):
    mod = types.ModuleType("pyperclip")
    mod.copy = copy or (lambda text: None)
    mod.paste = paste or (lambda: "")
    monkeypatch.setitem(sys.modules, "pyperclip", mod)


def test_copy_to_clipboard_wsl_empty_and_tkinter(monkeypatch):
    monkeypatch.setattr(copy_as, "_is_wsl", lambda: True)
    monkeypatch.setattr(copy_as, "_copy_via_wsl", lambda text: True)
    assert copy_as.copy_to_clipboard("x") is True

    monkeypatch.setattr(copy_as, "_is_wsl", lambda: False)
    assert copy_as.copy_to_clipboard("") is False

    _install_tk(monkeypatch, lambda: _FakeTk())
    assert copy_as.copy_to_clipboard("hello") is True


def test_copy_to_clipboard_xclip_and_xsel(monkeypatch):
    _install_tk(monkeypatch, lambda: _FakeTk(fail_on="withdraw"))
    monkeypatch.setattr(copy_as, "_x11_display_ok", lambda: True)
    monkeypatch.setattr(
        copy_as, "_find_executable", lambda name: f"/usr/bin/{name}" if name in ("xclip", "xsel") else None
    )

    runs = []

    def _run(cmd, **kwargs):
        runs.append(cmd)
        if cmd[0].endswith("xclip"):
            return types.SimpleNamespace(returncode=1, stderr=b"clipboard error")
        return types.SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(copy_as.subprocess, "run", _run)
    assert copy_as.copy_to_clipboard("hello") is True
    assert runs == [["/usr/bin/xclip", "-selection", "clipboard"], ["/usr/bin/xsel", "--clipboard", "--input"]]


def test_copy_to_clipboard_gtk_and_exceptions(monkeypatch):
    _install_tk(monkeypatch, lambda: _FakeTk(fail_on="withdraw"))
    monkeypatch.setattr(copy_as, "_x11_display_ok", lambda: True)
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: "/usr/bin/xclip" if name == "xclip" else None)

    def _run(cmd, **kwargs):
        if cmd[0].endswith("xclip"):
            raise subprocess.TimeoutExpired(cmd="xclip", timeout=2)
        return types.SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(copy_as.subprocess, "run", _run)
    assert copy_as.copy_to_clipboard("hello") is True

    # GTK returns nonzero, then wl-copy succeeds.
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: "/usr/bin/wl-copy" if name == "wl-copy" else None)

    def _run_gtk_fail(cmd, **kwargs):
        if cmd[0] == "python3":
            return types.SimpleNamespace(returncode=1, stderr=b"gtk error")
        return types.SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(copy_as.subprocess, "run", _run_gtk_fail)
    assert copy_as.copy_to_clipboard("hello") is True


def test_copy_to_clipboard_wl_pyperclip_and_total_failure(monkeypatch):
    _install_tk(monkeypatch, lambda: _FakeTk(fail_on="withdraw"))
    monkeypatch.setattr(copy_as, "_x11_display_ok", lambda: False)
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: "/usr/bin/wl-copy" if name == "wl-copy" else None)

    monkeypatch.setattr(copy_as.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(returncode=0, stderr=b""))
    assert copy_as.copy_to_clipboard("hello") is True

    monkeypatch.setattr(
        copy_as.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(returncode=1, stderr=b"fail")
    )
    copied = []
    _install_pyperclip(monkeypatch, copy=lambda text: copied.append(text))
    assert copy_as.copy_to_clipboard("hello") is True
    assert copied == ["hello"]

    _install_pyperclip(monkeypatch, copy=lambda text: (_ for _ in ()).throw(RuntimeError("no pyperclip")))
    assert copy_as.copy_to_clipboard("hello") is False

    monkeypatch.setattr(copy_as.subprocess, "run", lambda cmd, **kw: (_ for _ in ()).throw(FileNotFoundError("gone")))
    _install_pyperclip(monkeypatch, copy=lambda text: (_ for _ in ()).throw(RuntimeError("no pyperclip")))
    assert copy_as.copy_to_clipboard("hello") is False


def test_copy_to_clipboard_individual_backend_success_and_failures(monkeypatch):
    _install_tk(monkeypatch, lambda: _FakeTk(fail_on="withdraw"))
    monkeypatch.setattr(copy_as, "_x11_display_ok", lambda: True)

    # xclip direct success.
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: "/usr/bin/xclip" if name == "xclip" else None)
    monkeypatch.setattr(copy_as.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(returncode=0, stderr=b""))
    assert copy_as.copy_to_clipboard("hello") is True

    # xsel non-zero + exceptions everywhere except pyperclip.
    monkeypatch.setattr(
        copy_as, "_find_executable", lambda name: f"/usr/bin/{name}" if name in ("xclip", "xsel") else None
    )

    def _run_fail(cmd, **kwargs):
        if cmd[0].endswith("xclip"):
            raise subprocess.TimeoutExpired(cmd="xclip", timeout=2)
        if cmd[0].endswith("xsel"):
            return types.SimpleNamespace(returncode=1, stderr=b"xsel error")
        if cmd[0] == "python3":
            raise FileNotFoundError("no python3")
        raise FileNotFoundError("no backend")

    monkeypatch.setattr(copy_as.subprocess, "run", _run_fail)
    copied = []
    _install_pyperclip(monkeypatch, copy=lambda text: copied.append(text))
    assert copy_as.copy_to_clipboard("hello") is True
    assert copied == ["hello"]

    # xsel exception branch.
    def _run_xsel_exc(cmd, **kwargs):
        if cmd[0].endswith("xsel"):
            raise subprocess.TimeoutExpired(cmd="xsel", timeout=2)
        if cmd[0] == "python3":
            return types.SimpleNamespace(returncode=1, stderr=b"gtk error")
        raise FileNotFoundError("no backend")

    monkeypatch.setattr(copy_as.subprocess, "run", _run_xsel_exc)
    _install_pyperclip(monkeypatch, copy=lambda text: (_ for _ in ()).throw(RuntimeError("no pyperclip")))
    assert copy_as.copy_to_clipboard("hello") is False


# ── paste_from_clipboard ──────────────────────────────────────────────────────


def test_paste_tkinter_paths(monkeypatch):
    roots = []

    def _factory():
        root = _FakeTk(clipboard="from-tk")
        roots.append(root)
        return root

    _install_tk(monkeypatch, _factory)
    assert copy_as.paste_from_clipboard() == "from-tk"
    assert roots[0].destroyed is True

    # Empty clipboard from Tk falls through to other backends (disabled here).
    _install_tk(monkeypatch, lambda: _FakeTk(clipboard="   "))
    monkeypatch.setattr(copy_as, "_is_wsl", lambda: False)
    monkeypatch.setattr(copy_as, "_x11_display_ok", lambda: False)
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: None)
    _install_pyperclip(monkeypatch, paste=lambda: "")
    assert copy_as.paste_from_clipboard() is None

    # Tk init failure and destroy failure are swallowed.
    _install_tk(monkeypatch, lambda: _FakeTk(fail_on="withdraw"))
    assert copy_as.paste_from_clipboard() is None
    _install_tk(monkeypatch, lambda: _FakeTk(fail_on="destroy", clipboard="ok"))
    assert copy_as.paste_from_clipboard() == "ok"


def test_paste_wsl_and_x11_backends(monkeypatch):
    _install_tk(monkeypatch, lambda: _FakeTk(clipboard=""))
    monkeypatch.setattr(copy_as, "_is_wsl", lambda: True)
    monkeypatch.setattr(copy_as, "_paste_via_wsl", lambda: "from-windows")
    assert copy_as.paste_from_clipboard() == "from-windows"

    monkeypatch.setattr(copy_as, "_is_wsl", lambda: False)
    monkeypatch.setattr(copy_as, "_x11_display_ok", lambda: True)
    monkeypatch.setattr(
        copy_as, "_find_executable", lambda name: f"/usr/bin/{name}" if name in ("xclip", "xsel") else None
    )

    runs = []

    def _run(cmd, **kwargs):
        runs.append(cmd)
        if cmd[0].endswith("xclip"):
            return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"xclip error")
        return types.SimpleNamespace(returncode=0, stdout=b"from-xsel", stderr=b"")

    monkeypatch.setattr(copy_as.subprocess, "run", _run)
    assert copy_as.paste_from_clipboard() == "from-xsel"
    assert runs[0] == ["/usr/bin/xclip", "-selection", "clipboard", "-o"]
    assert runs[1] == ["/usr/bin/xsel", "--clipboard", "--output"]


def test_paste_gtk_wl_pyperclip_and_failure(monkeypatch):
    _install_tk(monkeypatch, lambda: _FakeTk(clipboard=""))
    monkeypatch.setattr(copy_as, "_is_wsl", lambda: False)
    monkeypatch.setattr(copy_as, "_x11_display_ok", lambda: True)
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: "/usr/bin/wl-paste" if name == "wl-paste" else None)

    def _run(cmd, **kwargs):
        if cmd[0] == "python3":
            return types.SimpleNamespace(returncode=0, stdout=b"from-gtk\n", stderr=b"")
        return types.SimpleNamespace(returncode=0, stdout=b"from-wl", stderr=b"")

    monkeypatch.setattr(copy_as.subprocess, "run", _run)
    assert copy_as.paste_from_clipboard() == "from-gtk"

    def _run_gtk_empty(cmd, **kwargs):
        if cmd[0] == "python3":
            return types.SimpleNamespace(returncode=0, stdout=b"\n", stderr=b"")
        return types.SimpleNamespace(returncode=0, stdout=b"from-wl", stderr=b"")

    monkeypatch.setattr(copy_as.subprocess, "run", _run_gtk_empty)
    assert copy_as.paste_from_clipboard() == "from-wl"

    monkeypatch.setattr(
        copy_as.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"err")
    )
    _install_pyperclip(monkeypatch, paste=lambda: "from-pyperclip")
    assert copy_as.paste_from_clipboard() == "from-pyperclip"

    _install_pyperclip(monkeypatch, paste=lambda: "  ")
    assert copy_as.paste_from_clipboard() is None
    _install_pyperclip(monkeypatch, paste=lambda: (_ for _ in ()).throw(RuntimeError("no pyperclip")))
    assert copy_as.paste_from_clipboard() is None

    monkeypatch.setattr(copy_as.subprocess, "run", lambda cmd, **kw: (_ for _ in ()).throw(FileNotFoundError("gone")))
    _install_pyperclip(monkeypatch, paste=lambda: (_ for _ in ()).throw(RuntimeError("no pyperclip")))
    assert copy_as.paste_from_clipboard() is None


def test_paste_xclip_direct_and_backend_exceptions(monkeypatch):
    _install_tk(monkeypatch, lambda: _FakeTk(clipboard=""))
    monkeypatch.setattr(copy_as, "_is_wsl", lambda: False)
    monkeypatch.setattr(copy_as, "_x11_display_ok", lambda: True)
    monkeypatch.setattr(
        copy_as, "_find_executable", lambda name: f"/usr/bin/{name}" if name in ("xclip", "xsel") else None
    )

    monkeypatch.setattr(
        copy_as.subprocess,
        "run",
        lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout=b"direct-xclip", stderr=b""),
    )
    assert copy_as.paste_from_clipboard() == "direct-xclip"

    def _run_exc(cmd, **kwargs):
        if cmd[0].endswith("xclip"):
            raise subprocess.TimeoutExpired(cmd="xclip", timeout=2)
        if cmd[0].endswith("xsel"):
            raise FileNotFoundError("no xsel")
        if cmd[0] == "python3":
            return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"wl error")

    monkeypatch.setattr(copy_as.subprocess, "run", _run_exc)
    _install_pyperclip(monkeypatch, paste=lambda: "fallback")
    assert copy_as.paste_from_clipboard() == "fallback"

    # xsel non-zero + GTK non-zero -> pyperclip empty -> None.
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: "/usr/bin/xsel" if name == "xsel" else None)

    def _run_nonzero(cmd, **kwargs):
        if cmd[0].endswith("xsel"):
            return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"xsel err")
        return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"gtk err")

    monkeypatch.setattr(copy_as.subprocess, "run", _run_nonzero)
    _install_pyperclip(monkeypatch, paste=lambda: "")
    assert copy_as.paste_from_clipboard() is None
