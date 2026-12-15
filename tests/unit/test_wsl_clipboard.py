"""WSL clipboard: the Windows interop path is used first and survives a round trip.

Owner: copy and paste did not work from inside WSL. Inside WSL there is no DISPLAY and no
xclip, so every X11 backend fails; `clip.exe` and `powershell.exe Get-Clipboard` are the only
working path. The tests mock the interop so they run everywhere and still pin the order.
"""

from __future__ import annotations

import sys
from types import ModuleType

from pentool.utils import copy_as


class _Completed:
    def __init__(self, returncode: int = 0, stdout: bytes = b"") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = b""


def test_copy_uses_clip_exe_when_running_under_wsl(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return _Completed(0)

    monkeypatch.setattr(copy_as, "_is_wsl", lambda: True)
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: "clip.exe" if name.startswith("clip") else None)
    monkeypatch.setattr(copy_as.subprocess, "run", fake_run)

    assert copy_as.copy_to_clipboard("hello") is True
    assert calls and calls[0][0] == "clip.exe"


def test_paste_uses_powershell_when_running_under_wsl(monkeypatch) -> None:
    """Without a usable display (console WSL) the Windows interop is the only reader."""
    monkeypatch.setattr(copy_as, "_paste_via_tkinter", lambda: None)
    monkeypatch.setattr(copy_as, "_is_wsl", lambda: True)
    monkeypatch.setattr(
        copy_as,
        "_find_executable",
        lambda name: "powershell.exe" if name.startswith("powershell") else None,
    )
    monkeypatch.setattr(
        copy_as.subprocess,
        "run",
        lambda args, **kwargs: _Completed(0, b"text from windows clipboard\r\n"),
    )

    assert copy_as.paste_from_clipboard() == "text from windows clipboard"


def test_paste_reads_through_tk_before_spawning_powershell(monkeypatch) -> None:
    """Tk answers in ~0.1 s where a PowerShell start costs ~4 s under WSL.

    On WSLg the X11 clipboard the Tk reads *is* the Windows clipboard, so the
    fast path is correct there; the slow interop stays as the fallback.
    """
    calls: list[list[str]] = []

    def no_subprocess(args, **kwargs):
        calls.append(args)
        return _Completed(0, b"from powershell")

    monkeypatch.setattr(copy_as, "_paste_via_tkinter", lambda: "fast tk text")
    monkeypatch.setattr(copy_as, "_is_wsl", lambda: True)
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: "powershell.exe")
    monkeypatch.setattr(copy_as.subprocess, "run", no_subprocess)

    assert copy_as.paste_from_clipboard() == "fast tk text"
    assert calls == [], "the slow Windows interop must not be spawned when Tk already answered"


def test_paste_falls_back_to_powershell_when_tk_has_nothing(monkeypatch) -> None:
    """An empty Tk read (no display / empty selection) must not end the chain."""
    monkeypatch.setattr(copy_as, "_paste_via_tkinter", lambda: None)
    monkeypatch.setattr(copy_as, "_is_wsl", lambda: True)
    monkeypatch.setattr(
        copy_as,
        "_find_executable",
        lambda name: "powershell.exe" if name.startswith("powershell") else None,
    )
    monkeypatch.setattr(
        copy_as.subprocess,
        "run",
        lambda args, **kwargs: _Completed(0, b"from windows\r\n"),
    )

    assert copy_as.paste_from_clipboard() == "from windows"


def test_paste_falls_through_when_the_windows_clipboard_is_empty(monkeypatch) -> None:
    """An empty Windows clipboard must not be mistaken for no clipboard: the chain continues.

    The GUI fallbacks are disabled on purpose: under WSLg tkinter opens a real X display and
    `clipboard_get()` returns whatever the developer has in the Windows clipboard, so the test
    would pass or fail depending on the machine's clipboard content (it failed locally with
    the owner's notes). The chain under test is PowerShell → (no GUI) → pyperclip.
    """
    import builtins

    real_import = builtins.__import__

    def _no_tkinter(name, *args, **kwargs):
        if name == "tkinter":
            raise ImportError("tkinter disabled in this hermetic test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_tkinter)
    monkeypatch.setattr(copy_as, "_x11_display_ok", lambda: False)
    monkeypatch.setattr(copy_as, "_paste_via_tkinter", lambda: None)
    monkeypatch.setattr(copy_as, "_is_wsl", lambda: True)

    def only_powershell(args, **kwargs):
        if "powershell" in str(args[0]):
            return _Completed(0, b"\r\n")
        raise FileNotFoundError("not installed")  # other backends are absent

    monkeypatch.setattr(
        copy_as,
        "_find_executable",
        lambda name: "powershell.exe" if name.startswith("powershell") else None,
    )
    monkeypatch.setattr(copy_as.subprocess, "run", only_powershell)

    fake = ModuleType("pyperclip")
    fake.paste = lambda: "from pyperclip"  # type: ignore[attr-defined]
    fake.copy = lambda text: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pyperclip", fake)

    assert copy_as.paste_from_clipboard() == "from pyperclip"


def test_broken_interop_does_not_raise(monkeypatch) -> None:
    """A disabled interop must degrade to the old chain, not break the copy."""

    def boom(args, **kwargs):
        # Only the interop binaries fail: a disabled WSL interop looks exactly like this.
        if "clip.exe" in str(args[0]) or "powershell" in str(args[0]):
            raise OSError("interop disabled")
        raise FileNotFoundError("not installed")

    monkeypatch.setattr(copy_as, "_is_wsl", lambda: True)
    monkeypatch.setattr(copy_as, "_find_executable", lambda name: None)
    monkeypatch.setattr(copy_as.subprocess, "run", boom)

    fake = ModuleType("pyperclip")
    fake.copy = lambda text: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pyperclip", fake)

    assert copy_as.copy_to_clipboard("x") is True
