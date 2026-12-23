"""Unit tests: utils/lightpanda.py and utils/auth_login.py with fakes.

No network, no real subprocess: Lightpanda binary lookup/download/fetch are
faked, and auth_login runs against an in-memory HTTP client double.
"""

from __future__ import annotations

import asyncio
import builtins
import types
from pathlib import Path

import pytest

from pentool.utils import auth_login
from pentool.utils import lightpanda as lp
from pentool.utils.parser import ParsedResponse


@pytest.fixture(autouse=True)
def _clean_auth_cache():
    auth_login._SESSION_CACHE.clear()
    yield
    auth_login._SESSION_CACHE.clear()


# ── lightpanda ────────────────────────────────────────────────────────────────


class _HomePath(Path):
    _home_dir = None

    @classmethod
    def home(cls):
        return cls._home_dir


@pytest.fixture
def fake_home(monkeypatch, tmp_path):
    _HomePath._home_dir = tmp_path
    monkeypatch.setattr(lp, "Path", _HomePath)
    return tmp_path


def test_find_lightpanda_binary_env_path_and_dedup(monkeypatch, tmp_path):
    env_bin = tmp_path / "env-lp"
    env_bin.write_text("bin", encoding="utf-8")
    path_bin = tmp_path / "path-lp"
    path_bin.write_text("bin", encoding="utf-8")
    monkeypatch.setattr(lp.os, "environ", {"LIGHTPANDA_BIN": str(env_bin)})
    monkeypatch.setattr(lp.shutil, "which", lambda name: str(path_bin))
    monkeypatch.setattr(lp.os, "access", lambda p, mode: True)
    monkeypatch.setattr(lp.Path, "expanduser", lambda self: self, raising=False)
    assert lp.find_lightpanda_binary() == str(env_bin)
    assert lp.is_lightpanda_available() is True

    # Invalid env path falls through to PATH.
    monkeypatch.setattr(lp.os, "environ", {"LIGHTPANDA_BIN": str(tmp_path / "missing")})
    monkeypatch.setattr(lp.os, "access", lambda p, mode: str(p) == str(path_bin))
    assert lp.find_lightpanda_binary() == str(path_bin)

    # Same invalid candidate from env and PATH is only checked once.
    missing = str(tmp_path / "missing-both")
    monkeypatch.setattr(lp.os, "environ", {"LIGHTPANDA_BIN": missing})
    monkeypatch.setattr(lp.shutil, "which", lambda name: missing)
    monkeypatch.setattr(lp.os, "access", lambda p, mode: False)
    assert lp.find_lightpanda_binary() is None

    monkeypatch.setattr(lp.shutil, "which", lambda name: None)
    monkeypatch.setattr(lp.os, "environ", {})
    assert lp.find_lightpanda_binary() is None
    monkeypatch.setattr(lp.os, "environ", {"LIGHTPANDA_BIN": ""})
    assert lp.is_lightpanda_available() is False


def test_detect_arch_and_decline_marker(monkeypatch, fake_home):
    monkeypatch.setattr(lp.os, "uname", lambda: types.SimpleNamespace(machine="x86_64"), raising=False)
    assert lp._detect_arch() == "x86_64"
    monkeypatch.setattr(lp.os, "uname", lambda: types.SimpleNamespace(machine="AARCH64"), raising=False)
    assert lp._detect_arch() == "aarch64"
    monkeypatch.setattr(lp.os, "uname", lambda: types.SimpleNamespace(machine="arm64"), raising=False)
    assert lp._detect_arch() == "aarch64"

    assert lp.install_declined() is False
    lp._remember_decline()
    assert lp.install_declined() is True
    marker = fake_home / ".config" / "pentool" / "lightpanda-declined"
    assert marker.read_text(encoding="utf-8") == "declined\n"

    # OSError while writing the marker is swallowed (asks again next time).
    blocked = fake_home / "blocked"
    blocked.write_text("file", encoding="utf-8")
    monkeypatch.setattr(lp, "_decline_marker", lambda: blocked / "marker")
    lp._remember_decline()
    assert blocked.is_file()


def test_ensure_with_consent_paths(monkeypatch, capsys):
    monkeypatch.setattr(lp, "find_lightpanda_binary", lambda: "/usr/bin/lightpanda")
    assert lp.ensure_lightpanda_with_consent() is True

    monkeypatch.setattr(lp, "find_lightpanda_binary", lambda: None)
    monkeypatch.setattr(lp, "install_declined", lambda: True)
    assert lp.ensure_lightpanda_with_consent() is False

    # No TTY -> prints manual hint and refuses.
    monkeypatch.setattr(lp, "install_declined", lambda: False)
    monkeypatch.setattr(lp.sys.stdin, "isatty", lambda: False)
    assert lp.ensure_lightpanda_with_consent() is False
    err = capsys.readouterr().err
    assert "Lightpanda not installed" in err

    # TTY + EOF/decline -> remembered and False.
    declined = []
    monkeypatch.setattr(lp.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(lp, "_remember_decline", lambda: declined.append(True))
    monkeypatch.setattr(builtins, "input", lambda prompt="": (_ for _ in ()).throw(EOFError()))
    assert lp.ensure_lightpanda_with_consent() is False
    assert declined == [True]
    err2 = capsys.readouterr().err
    assert "пропускаю загрузку" in err2

    # TTY + yes -> delegates to installer; auto_yes skips the prompt.
    calls = []
    monkeypatch.setattr(lp, "ensure_lightpanda_installed_sync", lambda: calls.append("install") or True)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "yes")
    assert lp.ensure_lightpanda_with_consent() is True
    assert calls == ["install"]

    monkeypatch.setattr(builtins, "input", lambda prompt="": (_ for _ in ()).throw(AssertionError("no prompt")))
    assert lp.ensure_lightpanda_with_consent(auto_yes=True) is True
    assert calls == ["install", "install"]


def test_ensure_installed_sync_paths(monkeypatch):
    monkeypatch.setattr(lp, "find_lightpanda_binary", lambda: "/bin/lightpanda")
    assert lp.ensure_lightpanda_installed_sync() is True

    monkeypatch.setattr(lp, "find_lightpanda_binary", lambda: None)
    loop_state = {"closed": False}

    class _Loop:
        def run_until_complete(self, coro):
            coro.close()
            return True

        def close(self):
            loop_state["closed"] = True

    monkeypatch.setattr(lp.asyncio, "new_event_loop", lambda: _Loop())
    assert lp.ensure_lightpanda_installed_sync() is True
    assert loop_state["closed"] is True

    class _BadLoop(_Loop):
        def run_until_complete(self, coro):
            coro.close()
            raise RuntimeError("loop failed")

    monkeypatch.setattr(lp.asyncio, "new_event_loop", lambda: _BadLoop())
    assert lp.ensure_lightpanda_installed_sync() is False


@pytest.mark.asyncio
async def test_ensure_installed_download_success_and_failures(monkeypatch, tmp_path):
    monkeypatch.setattr(lp, "find_lightpanda_binary", lambda: "/bin/lightpanda")
    assert await lp.ensure_lightpanda_installed() is True

    monkeypatch.setattr(lp, "find_lightpanda_binary", lambda: None)
    monkeypatch.setattr(lp, "_detect_arch", lambda: "aarch64")
    home = tmp_path / "home"
    _HomePath._home_dir = home
    monkeypatch.setattr(lp, "Path", _HomePath)

    payload = b"x" * 5_000_001

    class _FakeUrlResp:
        def __init__(self, chunks, total):
            self.headers = {"Content-Length": str(total)}
            self._chunks = list(chunks)
            self.read_sizes = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            self.read_sizes.append(size)
            return self._chunks.pop(0) if self._chunks else b""

    request_urls = []

    class _FakeRequest:
        def __init__(self, url, headers=None):
            request_urls.append(url)
            self.headers = headers

    monkeypatch.setattr("urllib.request.Request", _FakeRequest)
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=0: _FakeUrlResp([payload], len(payload)),
    )
    assert await lp.ensure_lightpanda_installed() is True
    dest = home / ".local" / "bin" / "lightpanda"
    assert dest.is_file()
    assert dest.stat().st_size == len(payload)
    assert not (home / ".local" / "bin" / "lightpanda.part").exists()
    assert "aarch64" in request_urls[0]

    # Too-small download is rejected and the part file removed.
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=0: _FakeUrlResp([b"tiny"], 4),
    )
    assert await lp.ensure_lightpanda_installed(force=True) is False
    assert not (home / ".local" / "bin" / "lightpanda.part").exists()

    # Download exception is swallowed; returns False.
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=0: (_ for _ in ()).throw(OSError("network down")),
    )
    assert await lp.ensure_lightpanda_installed(force=True) is False


@pytest.mark.asyncio
async def test_lightpanda_fetch_html_paths(monkeypatch):
    monkeypatch.setattr(lp, "find_lightpanda_binary", lambda: None)
    assert await lp.lightpanda_fetch_html("https://a.test/") is None

    monkeypatch.setattr(lp, "find_lightpanda_binary", lambda: "/bin/lightpanda")
    monkeypatch.setattr(lp, "lightpanda_args", lambda: ["--http-header", "X: 1"])

    class _Proc:
        def __init__(self, out=b"<html>", code=0):
            self._out = out
            self.returncode = code
            self.killed = False

        async def communicate(self):
            return self._out, b""

        def kill(self):
            self.killed = True

    created_cmds = []

    async def _fake_exec(*cmd, **kwargs):
        created_cmds.append((cmd, kwargs))
        return _Proc(b"<html>rendered</html>")

    monkeypatch.setattr(lp.asyncio, "create_subprocess_exec", _fake_exec)
    html = await lp.lightpanda_fetch_html("https://a.test/", timeout=5.0)
    assert html == "<html>rendered</html>"
    assert created_cmds[0][0] == (
        "/bin/lightpanda",
        "fetch",
        "--dump",
        "html",
        "--http-header",
        "X: 1",
        "https://a.test/",
    )
    assert created_cmds[0][1]["env"]["LIGHTPANDA_NO_COLOR"] == "1"

    async def _empty_exec(*cmd, **kwargs):
        return _Proc(b"", 0)

    monkeypatch.setattr(lp.asyncio, "create_subprocess_exec", _empty_exec)
    assert await lp.lightpanda_fetch_html("https://a.test/") is None

    async def _fail_exec(*cmd, **kwargs):
        return _Proc(b"out", 2)

    monkeypatch.setattr(lp.asyncio, "create_subprocess_exec", _fail_exec)
    assert await lp.lightpanda_fetch_html("https://a.test/") is None

    # Timeout kills the process; kill errors are swallowed.
    class _HangingProc(_Proc):
        def kill(self):
            raise RuntimeError("kill failed")

    async def _hang_exec(*cmd, **kwargs):
        return _HangingProc()

    async def _timeout_wait_for(coro, timeout):
        coro.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(lp.asyncio, "create_subprocess_exec", _hang_exec)
    monkeypatch.setattr(lp.asyncio, "wait_for", _timeout_wait_for)
    assert await lp.lightpanda_fetch_html("https://a.test/") is None

    # Subprocess creation error returns None.
    async def _boom_exec(*cmd, **kwargs):
        raise OSError("exec failed")

    monkeypatch.setattr(lp.asyncio, "create_subprocess_exec", _boom_exec)
    assert await lp.lightpanda_fetch_html("https://a.test/") is None


# ── auth_login ────────────────────────────────────────────────────────────────


def _resp(status=200, headers=None, body="") -> ParsedResponse:
    return ParsedResponse(status=status, headers=dict(headers or {}), body=body)


TOKEN = "0123456789abcdef0123456789abcdef"  # pragma: allowlist secret


class _FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.closed = False
        self.close_error = None

    async def send(self, req):
        self.requests.append(req)
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def test_extract_phpsessid_list_without_match_and_token_orders():
    assert auth_login.extract_phpsessid(["foo=1; path=/", "bar=2"]) is None
    assert auth_login.extract_phpsessid(["x=1", "PHPSESSID=sid123; path=/"]) == "sid123"
    assert auth_login.extract_phpsessid("PHPSESSID=abc; path=/") == "abc"
    html = f'<input name="user_token" value="{TOKEN}">'
    assert auth_login.extract_user_token(html) == TOKEN
    html_rev = f'<input value="{TOKEN}" name="user_token">'
    assert auth_login.extract_user_token(html_rev) == TOKEN
    assert auth_login.extract_user_token("<input name='other' value='x'>") is None


@pytest.mark.asyncio
async def test_build_session_headers_success_rotation_cache_and_close_error(monkeypatch):
    fake = _FakeHttp(
        [
            _resp(200, {"Set-Cookie": "PHPSESSID=abc; path=/"}, f'<input name="user_token" value="{TOKEN}">'),
            _resp(200, {"Set-Cookie": "PHPSESSID=rotated; path=/"}, ""),
            _resp(200, {}, "app page"),
        ]
    )
    headers = await auth_login.build_session_headers(
        url="https://dvwa.test",
        username="admin",
        password="p@ss word",  # pragma: allowlist secret
        extra_cookie_fragment="security=low",
        http_client=fake,
    )
    assert headers == {"Cookie": "PHPSESSID=rotated; security=low"}
    assert len(fake.requests) == 3
    login_get, login_post, index_get = fake.requests
    assert (login_get.method, login_get.url) == ("GET", "https://dvwa.test/login.php")
    assert (login_post.method, login_post.url) == ("POST", "https://dvwa.test/login.php")
    assert login_post.headers["Cookie"] == "PHPSESSID=abc; security=low"
    assert login_post.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert "username=admin" in login_post.body
    assert "password=p%40ss+word" in login_post.body
    assert f"user_token={TOKEN}" in login_post.body
    assert "Login=Login" in login_post.body
    assert (index_get.method, index_get.url) == ("GET", "https://dvwa.test/index.php")
    assert index_get.headers["Cookie"] == "PHPSESSID=rotated; security=low"

    # Cache hit returns the same headers without any new requests.
    cached = await auth_login.build_session_headers(
        url="https://dvwa.test",
        username="admin",
        password="p@ss word",  # pragma: allowlist secret
        http_client=fake,
    )
    assert cached == headers
    assert len(fake.requests) == 3

    # Expired cache entry triggers a fresh login.
    key = auth_login._cache_key("https://dvwa.test", "admin")
    auth_login._SESSION_CACHE[key] = (0.0, {"Cookie": "stale"})
    fresh = _FakeHttp(
        [
            _resp(200, {"Set-Cookie": "PHPSESSID=new"}, ""),
            _resp(200, {}, ""),
            _resp(200, {}, ""),
        ]
    )
    refreshed = await auth_login.build_session_headers(
        url="https://dvwa.test",
        username="admin",
        password="pw",  # pragma: allowlist secret
        http_client=fresh,
    )
    assert refreshed == {"Cookie": "PHPSESSID=new"}
    assert len(fresh.requests) == 3

    # Owned client with failing close(): close error is swallowed.
    owned = _FakeHttp(
        [
            _resp(200, {"Set-Cookie": "PHPSESSID=own"}, f'<input name="user_token" value="{TOKEN}">'),
            _resp(302, {"Set-Cookie": "PHPSESSID=own2"}, ""),
            _resp(302, {"Location": "/welcome.php"}, ""),
        ]
    )
    owned.close_error = RuntimeError("close failed")
    monkeypatch.setattr("pentool.utils.http_client.HTTPClient", lambda **kwargs: owned)
    result = await auth_login.build_session_headers(
        url="https://app.test",
        username="u",
        password="p",
        use_cache=False,
    )
    assert result == {"Cookie": "PHPSESSID=own2"}
    assert owned.closed is True


@pytest.mark.asyncio
async def test_build_session_headers_no_cookie_and_error_paths():
    # No CSRF token and no Set-Cookie: cookie fragment only from extra fragment.
    fake = _FakeHttp([_resp(200, {}, ""), _resp(200, {}, ""), _resp(200, {}, "")])
    headers = await auth_login.build_session_headers(
        url="https://app.test",
        username="u",
        password="p",
        extra_cookie_fragment="security=low",
        use_cache=False,
        http_client=fake,
    )
    assert headers == {"Cookie": "security=low"}
    assert "user_token" not in fake.requests[1].body

    # Non-200/302 login GET fails fast.
    bad_login = _FakeHttp([_resp(500, {}, "")])
    with pytest.raises(RuntimeError, match="status 500"):
        await auth_login.build_session_headers(
            url="https://app.test",
            username="u",
            password="p",
            http_client=bad_login,
        )

    # Redirect back to login means auth did not stick.
    redirect = _FakeHttp([_resp(200, {}, ""), _resp(200, {}, ""), _resp(302, {"Location": "/login.php"}, "")])
    with pytest.raises(RuntimeError, match="redirected to /login.php"):
        await auth_login.build_session_headers(
            url="https://app.test",
            username="u",
            password="p",
            http_client=redirect,
        )

    # Unexpected status on app page.
    weird = _FakeHttp([_resp(200, {}, ""), _resp(200, {}, ""), _resp(500, {}, "")])
    with pytest.raises(RuntimeError, match="unexpected status 500"):
        await auth_login.build_session_headers(
            url="https://app.test",
            username="u",
            password="p",
            http_client=weird,
        )
