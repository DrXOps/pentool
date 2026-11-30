"""Pentool API layer — public interface between modules/ and TUI/CLI.

The names below are **re-exports only**, and they are resolved on first use
(PEP 562). This module used to import all nine API modules at import time, so
`import pentool.api.proxy_api` — which is what the TUI needs for its very first
frame — also dragged in the Intruder, Repeater, Sequencer, Spider, Target,
Decoder and Comparer engines (and, through them, `pyarrow`). Nothing in the app
asks for more than one of these families at a time, so the facade now costs one
`importlib.import_module` per name actually requested.

Both spellings keep working:

    from pentool.api import RepeaterAPI      # resolved now
    pentool.api.RepeaterAPI                  # resolved now
"""

import importlib
import pkgutil
from typing import Any

__path__ = pkgutil.extend_path(__path__, __name__)

#: Public name → module that defines it.
_EXPORTS: dict[str, str] = {
    # Comparer
    "CompareStats": "pentool.api.comparer_api",
    "DiffLine": "pentool.api.comparer_api",
    "DiffResult": "pentool.api.comparer_api",
    "compare": "pentool.api.comparer_api",
    "compare_lines": "pentool.api.comparer_api",
    # Decoder / Comparer / Sequencer — functional APIs without a wrapper class
    "OP_LABELS": "pentool.api.decoder_api",
    "OPERATIONS": "pentool.api.decoder_api",
    "DecoderChain": "pentool.api.decoder_api",
    "decode_op": "pentool.api.decoder_api",
    "decode_smart": "pentool.api.decoder_api",
    "encode_op": "pentool.api.decoder_api",
    "run_chain": "pentool.api.decoder_api",
    # Intruder
    "IntruderAPI": "pentool.api.intruder_api",
    "IntruderAttack": "pentool.api.intruder_api",
    "IntruderConfig": "pentool.api.intruder_api",
    # Proxy
    "InterceptedRequest": "pentool.api.proxy_api",
    "MatchReplaceRule": "pentool.api.proxy_api",
    "ProxyAPI": "pentool.api.proxy_api",
    # Repeater
    "RepeaterAPI": "pentool.api.repeater_api",
    # Sequencer
    "Sequencer": "pentool.api.sequencer_api",
    "SequencerReport": "pentool.api.sequencer_api",
    "charset_size": "pentool.api.sequencer_api",
    "token_entropy": "pentool.api.sequencer_api",
    # Spider / Target
    "SpiderAPI": "pentool.api.spider_api",
    "TargetAPI": "pentool.api.target_api",
}

#: Scanner is a PRO-only module (see docs on licensing/trial). Its source ships
#: separately (downloaded via 'pentool license trial'/'activate' into
#: ~/.pentool/pro/) and is absent on a bare `pip install pentool`. Callers check
#: `SCANNER_AVAILABLE` before using `ScannerAPI`.
_SCANNER_MODULE = "pentool.api.scanner_api"

__all__ = [
    # Proxy
    "ProxyAPI",
    "InterceptedRequest",
    "MatchReplaceRule",
    # Repeater
    "RepeaterAPI",
    # Scanner (PRO — may be None, see SCANNER_AVAILABLE)
    "ScannerAPI",
    "SCANNER_AVAILABLE",
    # Intruder
    "IntruderAPI",
    "IntruderConfig",
    "IntruderAttack",
    # Spider
    "SpiderAPI",
    # Target
    "TargetAPI",
    # Decoder
    "OPERATIONS",
    "OP_LABELS",
    "DecoderChain",
    "decode_op",
    "decode_smart",
    "encode_op",
    "run_chain",
    # Comparer
    "compare",
    "compare_lines",
    "CompareStats",
    "DiffLine",
    "DiffResult",
    # Sequencer
    "Sequencer",
    "SequencerReport",
    "token_entropy",
    "charset_size",
]


def _resolve_scanner() -> Any:
    """ScannerAPI when the PRO module is installed, None otherwise."""
    try:
        value, available = importlib.import_module(_SCANNER_MODULE).ScannerAPI, True
    except ImportError:
        value, available = None, False
    globals()["ScannerAPI"] = value
    globals()["SCANNER_AVAILABLE"] = available
    return value


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        value = getattr(importlib.import_module(_EXPORTS[name]), name)
        globals()[name] = value
        return value
    if name == "ScannerAPI":
        return _resolve_scanner()
    if name == "SCANNER_AVAILABLE":
        _resolve_scanner()
        return bool(globals()["SCANNER_AVAILABLE"])
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
