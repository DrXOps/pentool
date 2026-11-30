"""One clock for every startup mark.

The marks answer a single question: which phase of a launch eats the seconds
before the first frame? They are only useful if they share one origin, so the
origin is set here — as early in the process as the package can get — and every
phase reports `startup: <phase> at <seconds since origin>`.

Why a separate module: `pentool/__init__.py` is the first thing Python touches
when the app starts, but it also *is* the app package, so it cannot be the place
that stores the clock without a re-import guard. A leaf module imported by
`__init__` before anything else is the earliest hook that still belongs to this
package.

Logging is deliberately resolved at call time, not import time: before
`setup_logging()` runs there is no file handler yet, and importing
`pentool.core.logging` from here at import time would smuggle that dependency
into the very first import of the package — the phase the marks are measuring.
"""

from __future__ import annotations

import time

#: Process start as far as this package can see it. Module import happens once.
_T0 = time.perf_counter()


def elapsed() -> float:
    """Seconds since the clock was armed (i.e. since `pentool` began importing)."""
    return time.perf_counter() - _T0


def mark(phase: str) -> float:
    """Write one `startup:` line and return the elapsed time it reported.

    Returns the value so a caller can also store it (the TUI does, to report how
    long the whole launch took without parsing its own log).
    """
    seconds = elapsed()
    from pentool.core.logging import get_logger

    get_logger("pentool.startup").info("startup: %s at %.2fs", phase, seconds)
    return seconds
