"""One AI façade for the whole app: state(), classify(), generate().

Installed 2026-12-18 from the staged copy in ``pentool/ai/gateway/gateway.py``
(design: ``pentool/ai/gateway-design.md``, acceptance tests:
``tests/unit/services/test_ai_gateway.py``).

Design constraints this file is written against (release-0.7 §2):

* **The verdict rule.** ``classify()`` returns scores and hint labels only. It
  never writes a finding and never calls ``save_findings``. A new finding can
  only come from a deterministic check.
* **Degradation.** With no model artefacts ``classify()`` returns None and
  ``state()['backend']`` reports what really runs. Nothing raises out of the
  façade: a scan must work exactly as before without ML.
* **Local only.** No network client is imported here. The Model MCP bridge is
  the existing loopback subprocess in ``provider.py``; nothing in this module
  opens a socket.
* **No new dependency.** The classifier backend is imported lazily and its
  absence is a normal state, not an error.

Step 1 (this file) wires ``state()`` and ``generate()`` over the existing
``MCPBackend`` and leaves ``classify()`` returning None. That is deliberately a
behaviour-preserving change: it gives the Dashboard and a future Agent MCP a
single place to ask "what AI is available", and it can ship in 0.7 separately
from the ML quality gate (recall ≥85 % / FP ≤5 % on an unseen app is not met
yet — develop/ml/HANDOFF.md §8).

Step 2 adds the ONNX classifier behind ``classify()``; step 3 wires it into
injection-point ordering behind a flag. Do not merge steps 2–3 into this one.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

__all__ = ["Gateway", "get_gateway", "reset_gateway"]


class Gateway:
    """The single AI façade. Cheap to construct, safe to call when AI is off."""

    def __init__(self, config: Any = None) -> None:
        self._config = config

    # ── state ───────────────────────────────────────────────────────────

    def state(self) -> dict[str, Any]:
        """What AI is actually available right now.

        Returns a dict with::

            backend     'model-mcp' | 'none'   ('ml' once step 2 lands)
            tier        'minimal'|'low'|'medium'|'high'|'ultra' | None
            classifier  '<onnx id>' | None
            generator_on  bool
            model       path / model id | None
            reason      why the state is what it is (for the CLI and logs)

        Never raises: a broken config must read as "no AI", not crash a scan.
        """
        try:
            from pentool.core.config import get_config

            config = self._config if self._config is not None else get_config()
        except Exception as exc:  # noqa: BLE001 — state() must always answer
            return self._state_dict("none", reason=f"config unavailable: {type(exc).__name__}")

        enabled = bool(getattr(config, "ai_enabled", False))
        if not enabled:
            return self._state_dict("none", reason="ai_enabled is off")

        # Model MCP: a live subprocess counts; a configured-but-dead one does not.
        try:
            from pentool.services.ai.provider import is_mcp_running

            running = bool(is_mcp_running())
        except Exception:  # noqa: BLE001
            running = False

        model = str(getattr(config, "ai_mcp_model_path", "") or "") or None
        if running:
            return self._state_dict("model-mcp", model=model, reason="MCP subprocess is alive")
        return self._state_dict("none", model=model, reason="AI is enabled but the model backend is not running")

    @staticmethod
    def _state_dict(
        backend: str,
        *,
        model: str | None = None,
        reason: str = "",
        tier: str | None = None,
        classifier: str | None = None,
        generator_on: bool = False,
    ) -> dict[str, Any]:
        return {
            "backend": backend,
            "tier": tier,
            "classifier": classifier,
            "generator_on": generator_on,
            "model": model,
            "reason": reason,
        }

    # ── fast path: classifier ───────────────────────────────────────────

    async def classify(self, request: str, response: str) -> dict[str, Any] | None:
        """Score a (request, response) pair. Returns None when there is no model.

        ``request`` and ``response`` MUST already be masked
        (``develop/ml/bench/mask_payload.py`` in the PoC tree; the packaged
        equivalent in step 2). The façade does not mask — it has no secret
        policy of its own.

        Step 1: always None. Step 2: returns
        ``{'scores': {head: p}, 'labels': [head, ...], 'model': id, 'tier': tier}``.

        The returned value is a HINT. Callers may reorder with it, explain with
        it, or ignore it. Nothing here decides that a finding exists.
        """
        return None

    # ── slow path: generative tasks ─────────────────────────────────────

    async def generate(self, task: str, context: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Run a registered generative task through whatever backend is up.

        Behaviour-preserving wrapper over the existing MCP bridge: callers that
        used ``ensure_backend()`` + ``backend.generate(...)`` can move here
        without a contract change. Returns None when no backend is running —
        the same "AI is optional" contract the services already rely on.
        """
        try:
            from pentool.services.ai.factory import ensure_backend

            backend = await ensure_backend(self._config)
        except Exception as exc:  # noqa: BLE001 — AI is optional everywhere
            log.debug("gateway.generate: no backend (%s)", exc)
            return None
        if backend is None:
            return None
        try:
            return await backend.generate(task, context)
        except Exception as exc:  # noqa: BLE001 — a model failure must not break the caller
            log.warning("gateway.generate: task %s failed: %s", task, type(exc).__name__)
            return None


#: One façade per process, mirroring factory._ACTIVE_BACKEND. Kept module-level
#: so the CLI and the TUI ask the same object.
_GATEWAY: Gateway | None = None


def get_gateway(config: Any = None) -> Gateway:
    """Return the process-wide façade (created lazily)."""
    global _GATEWAY
    if _GATEWAY is None:
        _GATEWAY = Gateway(config)
    return _GATEWAY


def reset_gateway() -> None:
    """Drop the cached façade — tests and a config reload need a fresh state()."""
    global _GATEWAY
    _GATEWAY = None
