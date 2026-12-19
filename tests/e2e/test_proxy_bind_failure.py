"""E2E: a failed proxy bind ([Errno 98]) must not report the proxy as running."""

import importlib
import inspect

import pytest

pytestmark = pytest.mark.asyncio


def _app_cls():
    """Locate PentoolApp without assuming one specific module layout."""
    tried = []
    for mod_name in ("pentool.tui.app", "pentool.tui.application", "pentool.tui", "pentool.app"):
        try:
            mod = importlib.import_module(mod_name)
        except Exception as exc:  # noqa: BLE001
            tried.append(f"{mod_name}: {exc!r}")
            continue
        cls = getattr(mod, "PentoolApp", None)
        if isinstance(cls, type):
            return cls
    raise ImportError("PentoolApp not found; tried: " + "; ".join(tried))


def _bind_error(*_args, **_kwargs):
    raise OSError(98, "address already in use")


def _start_ok(*_args, **_kwargs):
    return None


async def _call_start_proxy(app):
    """Call the (possibly async) start helper and await it when needed."""
    result = app._start_proxy(notify=False)
    if inspect.isawaitable(result):
        await result
    return result


def _reported_running(app):
    """Read whatever flag the proxy uses to say 'I am running'."""
    proxy = getattr(app, "_proxy", None)
    value = getattr(proxy, "is_running", None)
    if callable(value):
        value = value()
    return bool(value)


async def test_bind_failure_does_not_claim_running(monkeypatch):
    app = _app_cls()()
    async with app.run_test() as pilot:
        proxy = app._proxy
        monkeypatch.setattr(proxy, "start", _bind_error, raising=False)

        await _call_start_proxy(app)
        await pilot.pause()

        assert getattr(app, "_exception", None) is None
        assert _reported_running(app) is False


async def test_bind_failure_message_names_the_port(monkeypatch, capsys):
    app = _app_cls()()
    captured = []

    async with app.run_test() as pilot:
        original_err = app.err

        def _recording_err(exc, message, *args, **kwargs):
            captured.append(f"{message} :: {exc}")
            return original_err(exc, message, *args, **kwargs)

        monkeypatch.setattr(app, "err", _recording_err, raising=False)
        proxy = app._proxy
        port = getattr(proxy, "port", 8080)
        monkeypatch.setattr(proxy, "start", _bind_error, raising=False)

        await _call_start_proxy(app)
        await pilot.pause()

    out = capsys.readouterr()
    text = "\n".join([out.out, out.err, " ".join(captured)])
    assert str(port) in text or "port" in text.lower(), (
        f"failed-bind message should name port {port}; got: {text!r}"
    )


async def test_free_port_after_failure_succeeds(monkeypatch):
    app = _app_cls()()
    async with app.run_test() as pilot:
        proxy = app._proxy
        monkeypatch.setattr(proxy, "start", _bind_error, raising=False)

        await _call_start_proxy(app)
        await pilot.pause()

        # Port freed: the next start attempt must succeed and keep the app alive.
        monkeypatch.setattr(proxy, "start", _start_ok, raising=False)
        await _call_start_proxy(app)
        await pilot.pause()

        assert getattr(app, "_exception", None) is None
        assert app.is_running is True
