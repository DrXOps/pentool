"""Terminal window opacity control: detection, adapter argv, config-driven start."""

from __future__ import annotations

import pytest

from pentool.utils import terminal_opacity as to

ENV_KEYS = (
    "KITTY_WINDOW_ID",
    "KITTY_LISTEN_ON",
    "TMUX",
    "TERM_PROGRAM",
    "WT_SESSION",
    "TERMINAL",
    "TERMINAL_EMULATOR",
    "TERM",
)


def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(to.shutil, "which", lambda name: "/usr/bin/kitten")
    # Detection is platform-dependent: on Windows an unknown TERM falls through to
    # the Win32 console branch. Pin Linux so the matrix below is deterministic.
    monkeypatch.setattr(to.sys, "platform", "linux")
    to.detect_terminal(force=True)


def test_kitty_with_remote_control(monkeypatch: pytest.MonkeyPatch) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    monkeypatch.setenv("KITTY_LISTEN_ON", "unix:/tmp/s")
    info = to.detect_terminal(force=True)
    assert info.kind == "kitty"
    assert info.remote_enabled is True


def test_kitty_without_remote_control_explains_how(monkeypatch: pytest.MonkeyPatch) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    info = to.detect_terminal(force=True)
    assert info.kind == "kitty"
    assert info.remote_enabled is False
    assert "allow_remote_control" in info.reason


@pytest.mark.parametrize(
    ("env", "kind"),
    [
        ({"WT_SESSION": "1"}, "windows_terminal"),
        ({"TERM": "alacritty"}, "alacritty"),
        ({"TERM": "xterm-ghostty"}, "ghostty"),
        ({"TERMINAL_EMULATOR": "WezTerm"}, "wezterm"),
        ({"TERM": "rxvt-unicode-256color"}, "urxvt"),
        ({"TERM_PROGRAM": "iTerm.app"}, "iterm2"),
        ({"TERM": "xterm"}, "unknown"),
    ],
)
def test_other_terminals(monkeypatch: pytest.MonkeyPatch, env: dict[str, str], kind: str) -> None:
    _clean_env(monkeypatch)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    info = to.detect_terminal(force=True)
    assert info.kind == kind
    assert info.remote_enabled is False


def test_non_interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    info = to.detect_terminal(force=True)
    assert info.kind == "non_interactive"


def _kitty_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    monkeypatch.setenv("KITTY_LISTEN_ON", "unix:/tmp/s")
    to.detect_terminal(force=True)


def test_set_window_opacity_kitty_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    _kitty_env(monkeypatch)
    calls: list[list[str]] = []

    def fake_run(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
        calls.append(list(argv))
        return 0, "", ""

    monkeypatch.setattr(to, "_run", fake_run)
    result = to.set_window_opacity(0.8)
    assert result.status == "applied"
    assert result.applied is True
    assert calls == [["kitten", "@", "--to", "unix:/tmp/s", "set-background-opacity", "0.80"]]


def test_set_window_opacity_kitty_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _kitty_env(monkeypatch)
    monkeypatch.setattr(to, "_run", lambda argv, timeout=3.0: (2, "", "boom"))
    result = to.set_window_opacity(0.8)
    assert result.status == "error"
    assert result.applied is False
    assert "2" in result.message


def test_set_window_opacity_clamps(monkeypatch: pytest.MonkeyPatch) -> None:
    _kitty_env(monkeypatch)
    seen: list[str] = []

    def fake_run(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
        seen.append(argv[-1])
        return 0, "", ""

    monkeypatch.setattr(to, "_run", fake_run)
    to.set_window_opacity(2.0)
    to.set_window_opacity(-1)
    assert seen == ["1.00", "0.00"]


def test_apply_on_start_noop_at_full_opacity(monkeypatch: pytest.MonkeyPatch) -> None:
    _kitty_env(monkeypatch)

    def fail(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
        raise AssertionError("kitten must not be called at full opacity")

    monkeypatch.setattr(to, "_run", fail)
    assert to.apply_on_start(1.0, True).applied is False


def test_apply_on_start_applies_saved_value(monkeypatch: pytest.MonkeyPatch) -> None:
    _kitty_env(monkeypatch)
    calls: list[list[str]] = []

    def fake_run(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
        calls.append(list(argv))
        return 0, "", ""

    monkeypatch.setattr(to, "_run", fake_run)
    result = to.apply_on_start(0.8, True)
    assert result.applied is True
    assert len(calls) == 1


def _no_remote_kitty(monkeypatch: pytest.MonkeyPatch) -> None:
    """kitty without remote control: no KITTY_LISTEN_ON."""
    _clean_env(monkeypatch)
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    to.detect_terminal(force=True)


def test_ensure_kitty_remote_control_creates_missing_file(tmp_path) -> None:
    conf = tmp_path / "kitty" / "kitty.conf"
    assert to.ensure_kitty_remote_control(conf) is True
    assert conf.exists()
    text = conf.read_text(encoding="utf-8")
    assert "allow_remote_control socket-only" in text
    assert "dynamic_background_opacity yes" in text


def test_ensure_kitty_remote_control_is_idempotent(tmp_path) -> None:
    conf = tmp_path / "kitty" / "kitty.conf"
    assert to.ensure_kitty_remote_control(conf) is True
    first = conf.read_text(encoding="utf-8")
    assert to.ensure_kitty_remote_control(conf) is False
    assert conf.read_text(encoding="utf-8") == first


def test_ensure_kitty_remote_control_keeps_existing_settings(tmp_path) -> None:
    conf = tmp_path / "kitty.conf"
    conf.write_text("font_size 12\nbackground_opacity 0.8\n", encoding="utf-8")
    assert to.ensure_kitty_remote_control(conf) is True
    text = conf.read_text(encoding="utf-8")
    assert "font_size 12" in text
    assert "background_opacity 0.8" in text
    assert "allow_remote_control socket-only" in text
    assert "dynamic_background_opacity yes" in text
    assert text.startswith("font_size 12\nbackground_opacity 0.8\n")


def test_ensure_kitty_remote_control_appends_only_missing_line(tmp_path) -> None:
    conf = tmp_path / "kitty.conf"
    conf.write_text("allow_remote_control socket-only\n", encoding="utf-8")
    assert to.ensure_kitty_remote_control(conf) is True
    text = conf.read_text(encoding="utf-8")
    assert text.count("allow_remote_control socket-only") == 1
    assert "dynamic_background_opacity yes" in text


def test_ensure_kitty_remote_control_creates_backup(tmp_path) -> None:
    conf = tmp_path / "kitty.conf"
    original = "font_size 12\n"
    conf.write_text(original, encoding="utf-8")
    assert to.ensure_kitty_remote_control(conf) is True
    backup = tmp_path / "kitty.conf.pentool.bak"
    assert backup.exists()
    assert backup.read_text(encoding="utf-8") == original


def test_ensure_kitty_remote_control_never_raises_on_oserror(tmp_path, monkeypatch) -> None:
    conf = tmp_path / "kitty.conf"

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(to.Path, "write_text", boom)
    assert to.ensure_kitty_remote_control(conf) is False


def test_apply_on_start_kitty_without_remote_configures_and_skips_kitten(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _no_remote_kitty(monkeypatch)
    conf = tmp_path / "kitty.conf"

    def fail(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
        raise AssertionError("kitten must not be called when enabling kitty.conf")

    monkeypatch.setattr(to, "_run", fail)
    result = to.apply_on_start(0.9, True, kitty_conf_path=conf)
    assert result.status == "configured"
    assert result.terminal == "kitty"
    assert result.applied is False
    assert result.message == "Kitty transparency enabled in kitty.conf — restart kitty to apply."
    assert conf.exists()


def test_apply_on_start_kitty_already_configured_is_idempotent(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _no_remote_kitty(monkeypatch)
    conf = tmp_path / "kitty.conf"
    conf.write_text("allow_remote_control socket-only\ndynamic_background_opacity yes\n", encoding="utf-8")
    before = conf.read_text(encoding="utf-8")

    def fail(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
        raise AssertionError("kitten must not be called when remote control is still off")

    monkeypatch.setattr(to, "_run", fail)
    result = to.apply_on_start(0.9, True, kitty_conf_path=conf)
    assert result.status == "not_enabled"
    assert conf.read_text(encoding="utf-8") == before


def test_apply_on_start_kitty_with_remote_applies(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _kitty_env(monkeypatch)
    conf = tmp_path / "kitty.conf"
    calls: list[list[str]] = []

    def fake_run(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
        calls.append(list(argv))
        return 0, "", ""

    monkeypatch.setattr(to, "_run", fake_run)
    result = to.apply_on_start(0.9, True, kitty_conf_path=conf)
    assert result.status == "applied"
    assert result.applied is True
    assert len(calls) == 1
    assert not conf.exists()


def test_kitty_conf_path_respects_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert to.kitty_conf_path() == tmp_path / "kitty" / "kitty.conf"


class _FakeWinDll:
    """Stand-in for a ctypes windll DLL: only the named functions exist."""

    def __init__(self, name: str, functions: dict[str, object]) -> None:
        self.name = name
        self._functions = functions
        self.accessed: list[str] = []

    def __getattr__(self, attr: str) -> object:
        self.accessed.append(attr)
        if attr not in self._functions:
            raise AttributeError(f"function '{attr}' not found")
        return self._functions[attr]


def _win32_console_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _clean_env(monkeypatch)
    monkeypatch.setattr(to.sys, "platform", "win32")
    to.detect_terminal(force=True)


def test_win32_zero_handle_errors_without_layered_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    layered: list[tuple[object, ...]] = []
    kernel32 = _FakeWinDll("kernel32", {"GetConsoleWindow": lambda: 0})
    user32 = _FakeWinDll(
        "user32",
        {
            "GetWindowLongW": lambda *a: 0,
            "SetWindowLongW": lambda *a: 1,
            "SetLayeredWindowAttributes": lambda *a: layered.append(a) or 1,
        },
    )
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": kernel32, "user32": user32})(), raising=False)
    result = to._set_win32(0.8)
    assert result.status == "error"
    assert result.applied is False
    assert result.terminal == "windows_conhost"
    assert "GetConsoleWindow" in result.message
    assert "GetConsoleWindow" in kernel32.accessed
    assert "GetConsoleWindow" not in user32.accessed
    assert layered == []


def test_win32_valid_handle_sets_layered_style_and_applies(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    calls: list[tuple[str, tuple[object, ...]]] = []
    kernel32 = _FakeWinDll("kernel32", {"GetConsoleWindow": lambda: 0x1234})
    user32 = _FakeWinDll(
        "user32",
        {
            "GetWindowLongW": lambda hwnd, idx: calls.append(("GetWindowLongW", (hwnd, idx))) or 0x100,
            "SetWindowLongW": lambda hwnd, idx, val: calls.append(("SetWindowLongW", (hwnd, idx, val))) or 1,
            "SetLayeredWindowAttributes": lambda hwnd, key, alpha, flags: (
                calls.append(("SetLayeredWindowAttributes", (hwnd, key, alpha, flags))) or 1
            ),
        },
    )
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": kernel32, "user32": user32})(), raising=False)
    result = to._set_win32(0.8)
    assert result.status == "applied"
    assert result.applied is True
    assert result.terminal == "windows_conhost"
    assert "GetConsoleWindow" in kernel32.accessed
    assert "GetConsoleWindow" not in user32.accessed
    assert calls == [
        ("GetWindowLongW", (0x1234, -20)),
        ("SetWindowLongW", (0x1234, -20, 0x100 | 0x80000)),
        ("SetLayeredWindowAttributes", (0x1234, 0, int(0.8 * 255), 0x2)),
    ]


def test_win32_style_failure_reports_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    layered: list[tuple[object, ...]] = []
    kernel32 = _FakeWinDll("kernel32", {"GetConsoleWindow": lambda: 0x1234})
    user32 = _FakeWinDll(
        "user32",
        {
            "GetWindowLongW": lambda hwnd, idx: 0,
            "SetWindowLongW": lambda hwnd, idx, val: 0,
            "SetLayeredWindowAttributes": lambda *a: layered.append(a) or 1,
        },
    )
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": kernel32, "user32": user32})(), raising=False)
    result = to._set_win32(0.8)
    assert result.status == "error"
    assert result.applied is False
    assert result.message != ""
    assert layered == []


def test_win32_missing_kernel32_export_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    kernel32 = _FakeWinDll("kernel32", {})
    user32 = _FakeWinDll("user32", {})
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": kernel32, "user32": user32})(), raising=False)
    result = to._set_win32(0.8)
    assert result.status == "error"
    assert result.applied is False
    assert "GetConsoleWindow" in result.message


def test_win32_console_dispatch_uses_kernel32(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    kernel32 = _FakeWinDll("kernel32", {"GetConsoleWindow": lambda: 0x1234})
    user32 = _FakeWinDll(
        "user32",
        {
            "GetWindowLongW": lambda hwnd, idx: 0,
            "SetWindowLongW": lambda hwnd, idx, val: 1,
            "SetLayeredWindowAttributes": lambda *a: 1,
        },
    )
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": kernel32, "user32": user32})(), raising=False)
    _win32_console_env(monkeypatch)
    result = to.set_window_opacity(0.5)
    assert result.status == "applied"
    assert result.applied is True
    assert result.terminal == "windows_conhost"
    assert "GetConsoleWindow" not in user32.accessed
