"""Secret masking and truncation for MCP tool output."""

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

_HEADER_RE = re.compile(
    r"(?im)^(\s*(?:cookie|authorization|set-cookie|x-api-key|proxy-authorization)\s*:\s*)(.+)$"
)
_QUERY_RE = re.compile(r"(?i)([?&](?:token|key|password|api_key|apikey)=)[^&\s#]+")
_JSON_KV_RE = re.compile(
    r'(?i)"(password|passwd|pwd|secret|token|api[_-]?key|apikey|session|authorization|cookie)"(\s*:\s*)"[^"]*"'
)

SECRET_KEY_RE = re.compile(
    r"(?i)pass(word|wd)?|pwd|secret|token|api[_-]?key|apikey|session|authorization|cookie"
)

MAX_ITEM_TEXT = 500


def mask_text(text: str) -> str:
    """Mask common secret patterns in text."""
    if not isinstance(text, str):
        return text
    text = _HEADER_RE.sub(r"\1***", text)
    text = _QUERY_RE.sub(r"\1***", text)
    text = _JSON_KV_RE.sub(r'"\1"\2"***"', text)
    return text


def mask_value(value: Any, _depth: int = 0) -> Any:
    """Recursively mask secret keys and string values."""
    if _depth >= 6:
        return value
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(key, str) and SECRET_KEY_RE.search(key):
                out[key] = "***"
            else:
                out[key] = mask_value(item, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [mask_value(item, _depth + 1) for item in value]
    return value


def truncate(text: Any, limit: int) -> tuple[Any, bool]:
    """Truncate a string to limit characters, reporting whether it was cut."""
    if isinstance(text, str):
        return text[:limit], len(text) > limit
    return text, False


def clean_item(item: dict) -> dict:
    """Mask and truncate string values in an item, marking truncation."""
    out: dict = {}
    truncated = False
    try:
        for key, value in item.items():
            if isinstance(value, str):
                masked = mask_text(value)
                cleaned, cut = truncate(masked, MAX_ITEM_TEXT)
                out[key] = cleaned
                if cut:
                    truncated = True
            else:
                out[key] = value
    except Exception:
        logger.debug("clean_item failed", exc_info=True)
    if truncated:
        out["truncated"] = True
    return out


def clamp(value: Any, low: int, high: int, default: int) -> int:
    """Coerce value to an int and clamp it into [low, high]."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(low, min(high, n))


__all__ = [
    "MAX_ITEM_TEXT",
    "SECRET_KEY_RE",
    "clamp",
    "clean_item",
    "mask_text",
    "mask_value",
    "truncate",
]
