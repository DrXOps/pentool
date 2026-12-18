"""Tests for the mixin → host guard (`tools/check_mixin_surface.py`) — BUG-45.

The guard exists because `ScannerScreen` called `self.notify_user()` from
`RequestContextMenuMixin` without a `NotifyMixin` in its MRO: an `AttributeError` that only
fired when a context-menu item was clicked. A checker that never fires is worse than none,
so each rule is exercised on a synthetic tree here, plus a pin on the real screens.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_TOOL = ROOT / "tools" / "check_mixin_surface.py"

_MIXIN_SRC = '''
class GreetMixin:
    """Mixin that expects the host to provide `notify_user`."""

    def hello(self):
        self.notify_user("hi")
'''

_HOST_OK_SRC = '''
from .greet import GreetMixin


class NotifyMixin:
    def notify_user(self, message):
        pass


class Host(GreetMixin, NotifyMixin):
    def run(self):
        self.hello()
'''

_HOST_BAD_SRC = '''
from .greet import GreetMixin


class BrokenHost(GreetMixin):
    def run(self):
        self.hello()
'''


def _load_tool():
    spec = importlib.util.spec_from_file_location("check_mixin_surface", _TOOL)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["check_mixin_surface"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def tool():
    return _load_tool()


def _tree(tmp_path: Path, host_src: str, mixin_src: str = _MIXIN_SRC) -> Path:
    """A mini package: `mixins/` holds the mixin and its provider, the screen is the host."""
    pkg = tmp_path / "pentool" / "tui"
    mixins = pkg / "mixins"
    screens = pkg / "screens"
    mixins.mkdir(parents=True)
    screens.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (mixins / "__init__.py").write_text("", encoding="utf-8")
    (mixins / "greet.py").write_text(mixin_src, encoding="utf-8")
    (mixins / "notify.py").write_text(
        "class NotifyMixin:\n    def notify_user(self, message):\n        pass\n", encoding="utf-8"
    )
    (screens / "host.py").write_text(host_src, encoding="utf-8")
    return tmp_path / "pentool" / "tui"


def test_a_mixin_call_the_host_cannot_answer_is_reported(tool, tmp_path: Path) -> None:
    root = _tree(tmp_path, _HOST_BAD_SRC)

    findings = tool.scan(roots=[root])

    assert findings, "the guard missed a mixin call that would raise AttributeError"
    messages = " ".join(message for _path, _line, message in findings)
    assert "BrokenHost" in messages
    assert "notify_user" in messages


def test_a_host_that_provides_the_helper_is_clean(tool, tmp_path: Path) -> None:
    root = _tree(tmp_path, _HOST_OK_SRC)

    assert tool.scan(roots=[root]) == []


def test_an_imported_helper_host_satisfies_the_contract(tool, tmp_path: Path) -> None:
    """`notify_user` comes from a class in the host's bases, not from the screen itself."""
    root = _tree(tmp_path, _HOST_OK_SRC)

    findings = tool.scan(roots=[root])

    assert findings == [], "a helper supplied by a base class must count as provided"


def test_textual_api_is_not_a_pentool_contract(tool, tmp_path: Path) -> None:
    """A widget may call Textual's own `notify`/`app` from a mixin without per-host copies."""
    mixin_src = '''
class GreetMixin:
    """Mixin that calls Textual's own API and the host's `notify_user`."""

    def hello(self):
        self.notify("hi", timeout=2)
        self.app.action_switch_module("scanner")
        self.notify_user("hodor")
'''
    src = '''
from .greet import GreetMixin


class Host(GreetMixin):
    def run(self):
        self.hello()
'''
    root = _tree(tmp_path, src, mixin_src)

    findings = tool.scan(roots=[root])
    messages = " ".join(message for _path, _line, message in findings)
    # Only the pentool helper is reported — Textual's `notify`/`app` are not a contract.
    assert "notify_user" in messages
    assert "self.notify," not in messages and "self.app" not in messages


# ── Pins on the real screens (BUG-45 was exactly this) ─────────────────────────

_PRO = ROOT / "pro" / "pentool" / "tui"
_REAL_ROOTS = [ROOT / "pentool" / "tui"] + ([_PRO] if _PRO.exists() else [])


def test_the_real_tui_passes_the_guard(tool) -> None:
    findings = tool.scan(roots=_REAL_ROOTS)
    assert findings == [], "mixin → host violations:\n  " + "\n  ".join(
        f"{path}:{line}: {message}" for path, line, message in findings
    )


def test_every_context_menu_host_provides_the_mixin_helpers() -> None:
    """The concrete regression of BUG-45: `notify_user` from RequestContextMenuMixin."""
    pytest.importorskip("textual")
    try:
        from pentool.tui.screens.scanner.screen import ScannerScreen
    except ModuleNotFoundError:  # pragma: no cover - core CI only
        pytest.skip("PRO tree not checked out")
    from pentool.tui.mixins.request_context_menu import RequestContextMenuMixin
    from pentool.tui.screens.intruder.screen import IntruderScreen
    from pentool.tui.screens.proxy.screen import ProxyScreen
    from pentool.tui.screens.repeater.screen import RepeaterScreen

    hosts = (ScannerScreen, ProxyScreen, RepeaterScreen, IntruderScreen)
    for host in hosts:
        assert issubclass(host, RequestContextMenuMixin), (
            f"{host.__name__} is expected to be a context-menu host"
        )

    import ast

    module = sys.modules[RequestContextMenuMixin.__module__]
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    used = {
        n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "self"
    }
    # Textual/DOM API and the mixin's own `_cm_*` methods are not host duties.
    from textual.widget import Widget

    textual = set()
    for cls in (Widget,):
        for base in cls.__mro__:
            textual |= set(vars(base))
    wanted = sorted(
        attr
        for attr in used
        if not attr.startswith("_cm_")
        and attr not in textual
        and not hasattr(RequestContextMenuMixin, attr)
        and not attr.startswith("__")
    )
    assert "notify_user" in wanted, "the guard's own list lost notify_user"

    for host in hosts:
        missing = [attr for attr in wanted if not hasattr(host, attr)]
        assert not missing, f"{host.__name__} cannot answer RequestContextMenuMixin: {missing}"
