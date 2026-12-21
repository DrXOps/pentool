"""Bundled documentation corpus for the MCP docs tools."""

from __future__ import annotations

import json
import re
from pathlib import Path

_DATA = Path(__file__).parent / "docs_data"
_MANIFEST: dict | None = None
_PAGES: dict[str, str] = {}
_WORD_RE = re.compile(r"\w+", re.UNICODE)
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


def manifest() -> dict:
    global _MANIFEST
    if _MANIFEST is None:
        _MANIFEST = json.loads((_DATA / "manifest.json").read_text(encoding="utf-8"))
    return _MANIFEST


def pages() -> list[dict]:
    return list(manifest().get("pages", []))


def page_by_id(doc_id: str) -> dict | None:
    for page in pages():
        if page.get("id") == doc_id:
            return page
    return None


def page_text(doc_id: str) -> str:
    if doc_id not in _PAGES:
        _PAGES[doc_id] = (_DATA / "docs" / f"{doc_id}.md").read_text(encoding="utf-8")
    return _PAGES[doc_id]


def tokens(text: str) -> list[str]:
    return [t.lower() for t in _WORD_RE.findall(text or "")]


def headings_of(text: str) -> list[dict]:
    """ATX headings outside fenced code blocks: [{level, text, line}] (1-based)."""
    out: list[dict] = []
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _HEADING_RE.match(line)
        if match:
            out.append(
                {
                    "level": len(match.group(1)),
                    "text": match.group(2).strip(),
                    "line": lineno,
                }
            )
    return out


def section_text(text: str, heading: str) -> str | None:
    """Section from *heading* (case-insensitive) through the next heading of the same or
    higher level. Returns the section text, or None when no such heading exists."""
    target = heading.strip().lower()
    lines = text.splitlines()
    marks = headings_of(text)
    for index, mark in enumerate(marks):
        if mark["text"].lower() == target:
            start = mark["line"] - 1
            level = mark["level"]
            end = len(lines)
            for later in marks[index + 1 :]:
                if later["level"] <= level:
                    end = later["line"] - 1
                    break
            return "\n".join(lines[start:end]).rstrip() + "\n"
    return None


__all__ = [
    "headings_of",
    "manifest",
    "page_by_id",
    "page_text",
    "pages",
    "section_text",
    "tokens",
]
