"""Terminal window opacity control: detection, adapter argv, config-driven start."""

from __future__ import annotations

from types import SimpleNamespace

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
    cfg = SimpleNamespace(terminal_opacity=1.0, terminal_opacity_autostart=True)
    monkeypatch.setattr("pentool.core.config.get_config", lambda: cfg)

    def fail(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
        raise AssertionError("kitten must not be called at full opacity")

    monkeypatch.setattr(to, "_run", fail)
    assert to.apply_on_start().applied is False


def test_apply_on_start_applies_saved_value(monkeypatch: pytest.MonkeyPatch) -> None:
    _kitty_env(monkeypatch)
    cfg = SimpleNamespace(terminal_opacity=0.8, terminal_opacity_autostart=True)
    monkeypatch.setattr("pentool.core.config.get_config", lambda: cfg)
    calls: list[list[str]] = []

    def fake_run(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
        calls.append(list(argv))
        return 0, "", ""

    monkeypatch.setattr(to, "_run", fake_run)
    result = to.apply_on_start()
    assert result.applied is True
    assert len(calls) == 1
