"""Real terminal WINDOW transparency control (not TUI widget opacity)."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

APPLIED = "applied"
UNSUPPORTED = "unsupported"
NOT_ENABLED = "not_enabled"
ERROR = "error"
CONFIGURED = "configured"

#: Kitty reads its config only at startup: these two lines enable remote control
#: and runtime background opacity. Pentool appends them once to the user's kitty.conf.
KITTY_REMOTE_LINES = (
    "allow_remote_control socket-only",
    "dynamic_background_opacity yes",
)

_cached: "TerminalInfo | None" = None


@dataclass(frozen=True)
class TerminalInfo:
    """Detected terminal and whether its window opacity can change at runtime."""

    name: str
    kind: str
    in_tmux: bool
    remote_enabled: bool
    reason: str


@dataclass(frozen=True)
class OpacityResult:
    """Outcome of one window-opacity request."""

    status: str
    terminal: str
    applied: bool
    message: str


def detect_terminal(force: bool = False) -> TerminalInfo:
    """Detect the terminal emulator; the result is cached per process."""
    global _cached
    if _cached is not None and not force:
        return _cached
    info = _detect()
    _cached = info
    return info


def _detect() -> TerminalInfo:
    if not sys.stdout.isatty():
        return TerminalInfo("non-interactive", "non_interactive", False, False, "")
    env = os.environ
    in_tmux = bool(env.get("TMUX"))
    term = env.get("TERM", "")
    if env.get("KITTY_WINDOW_ID") or term == "xterm-kitty":
        enabled = bool(env.get("KITTY_LISTEN_ON")) and shutil.which("kitten") is not None
        reason = ""
        if not enabled:
            reason = (
                "In kitty.conf add `allow_remote_control socket-only` and "
                "`dynamic_background_opacity yes`, then restart kitty."
            )
        elif in_tmux:
            reason = "Running inside tmux: kitty remote control still changes the whole window."
        return TerminalInfo("kitty", "kitty", in_tmux, enabled, reason)
    if env.get("TERM_PROGRAM") == "iTerm.app":
        return TerminalInfo(
            "iTerm2",
            "iterm2",
            in_tmux,
            False,
            "iTerm2 needs its Python API; enable it in Preferences -> General -> Magic.",
        )
    if env.get("WT_SESSION"):
        return TerminalInfo(
            "Windows Terminal",
            "windows_terminal",
            in_tmux,
            False,
            "Windows Terminal has no runtime API: set opacity in settings.json and restart.",
        )
    if term == "alacritty" or env.get("TERMINAL") == "alacritty":
        return TerminalInfo("Alacritty", "alacritty", in_tmux, False, "Alacritty sets opacity only in its config file.")
    if term == "xterm-ghostty":
        return TerminalInfo("Ghostty", "ghostty", in_tmux, False, "Ghostty has no runtime opacity API.")
    if env.get("TERMINAL_EMULATOR") == "WezTerm":
        return TerminalInfo("WezTerm", "wezterm", in_tmux, False, "WezTerm sets opacity only in its config file.")
    if "rxvt-unicode" in term:
        return TerminalInfo("urxvt", "urxvt", in_tmux, False, "urxvt alpha is set only by X resources at start.")
    if sys.platform == "win32":
        return TerminalInfo("Windows console", "windows_conhost", in_tmux, True, "")
    return TerminalInfo(term or "unknown", "unknown", in_tmux, False, "This terminal has no runtime window transparency API.")


def supports_window_opacity() -> bool:
    """Whether the current terminal can change its window opacity at runtime."""
    return detect_terminal().remote_enabled


def _run(argv: list[str], timeout: float = 3.0) -> tuple[int, str, str]:
    """Run a terminal adapter command; returns (code, stdout, stderr)."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


#: Win32 constants for the layered-window path.
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x80000
LWA_ALPHA = 0x2


def _set_win32(value: float) -> OpacityResult:
    import ctypes

    try:
        # GetConsoleWindow lives in kernel32.dll; the layered-window calls live in user32.dll.
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if not hwnd:
            return OpacityResult(ERROR, "windows_conhost", False, "GetConsoleWindow returned no window")
        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if not user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_LAYERED):
            return OpacityResult(ERROR, "windows_conhost", False, "SetWindowLongW(WS_EX_LAYERED) failed")
        ok = user32.SetLayeredWindowAttributes(hwnd, 0, int(value * 255), LWA_ALPHA)
        if ok:
            return OpacityResult(APPLIED, "windows_conhost", True, "")
        return OpacityResult(ERROR, "windows_conhost", False, "SetLayeredWindowAttributes failed")
    except (OSError, AttributeError) as exc:
        return OpacityResult(ERROR, "windows_conhost", False, str(exc)[:120])


def set_window_opacity(value: float) -> OpacityResult:
    """Apply terminal window opacity (0.0 transparent .. 1.0 opaque). Never raises."""
    value = min(1.0, max(0.0, float(value)))
    info = detect_terminal()
    if info.kind == "kitty":
        if not info.remote_enabled:
            return OpacityResult(NOT_ENABLED, "kitty", False, info.reason)
        argv = [
            "kitten",
            "@",
            "--to",
            os.environ.get("KITTY_LISTEN_ON", ""),
            "set-background-opacity",
            f"{value:.2f}",
        ]
        code, _out, err = _run(argv)
        if code == 0:
            return OpacityResult(APPLIED, "kitty", True, "")
        return OpacityResult(ERROR, "kitty", False, f"kitten exited {code}: {err.strip()[:120]}")
    if info.kind == "windows_conhost":
        return _set_win32(value)
    if info.kind == "non_interactive":
        return OpacityResult(UNSUPPORTED, info.kind, False, "")
    status = NOT_ENABLED if info.kind == "iterm2" else UNSUPPORTED
    return OpacityResult(status, info.kind, False, info.reason)


def kitty_conf_path() -> Path:
    """Path to the user's kitty.conf: $XDG_CONFIG_HOME/kitty/kitty.conf or ~/.config/kitty/kitty.conf."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "kitty" / "kitty.conf"


def ensure_kitty_remote_control(conf_path: Path | None = None) -> bool:
    """Add the two kitty.conf lines that enable runtime transparency. Never raises.

    Appends `allow_remote_control socket-only` and `dynamic_background_opacity yes`
    only when the exact line is absent, so existing settings are never touched.
    A one-time backup `kitty.conf.pentool.bak` is written before the first change.
    Kitty reads its config at startup, so the change applies on the next kitty launch.

    Returns True when the file was changed, False when it was already fine or on OSError.
    """
    target = Path(conf_path) if conf_path is not None else kitty_conf_path()
    try:
        existing = target.read_text(encoding="utf-8") if target.exists() else ""
        present = {line.strip() for line in existing.splitlines()}
        missing = [line for line in KITTY_REMOTE_LINES if line not in present]
        if not missing:
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = target.with_name(target.name + ".pentool.bak")
        if target.exists() and not backup.exists():
            backup.write_text(existing, encoding="utf-8")
        prefix = existing
        if prefix and not prefix.endswith("\n"):
            prefix += "\n"
        addition = "".join(line + "\n" for line in missing)
        target.write_text(prefix + addition, encoding="utf-8")
        logger.info(
            "terminal_opacity: added %s to %s — restart kitty to apply",
            ", ".join(missing),
            target,
        )
        return True
    except OSError as exc:
        logger.debug("terminal_opacity: could not update %s: %s", target, exc)
        return False


def apply_on_start(value: float = 1.0, autostart: bool = True, kitty_conf_path: Path | None = None) -> OpacityResult:
    """Apply the saved terminal_opacity at startup when autostart is on. Never raises.

    The caller passes the config values in: `utils` must not import `core` (layer rule).
    On kitty without remote control, the required kitty.conf lines are added automatically
    and the result is `configured` (takes effect on the next kitty start).
    """
    try:
        opacity = float(value)
        enabled = bool(autostart)
    except (TypeError, ValueError) as exc:
        logger.debug("terminal_opacity: bad value %r: %s", value, exc)
        return OpacityResult(ERROR, detect_terminal().kind, False, "")
    if not enabled or opacity >= 0.999:
        return OpacityResult(APPLIED, detect_terminal().kind, False, "")
    info = detect_terminal()
    if info.kind == "kitty" and not info.remote_enabled:
        if ensure_kitty_remote_control(kitty_conf_path):
            return OpacityResult(
                CONFIGURED,
                "kitty",
                False,
                "Kitty transparency enabled in kitty.conf — restart kitty to apply.",
            )
    return set_window_opacity(opacity)
