"""HTTP request/response editor widget with syntax highlighting."""

from __future__ import annotations

import time
from collections import defaultdict
from pathlib import Path

from textual import events as _tevents
from textual import on
from textual.app import ComposeResult
from textual.css.query import NoMatches
from textual.message import Message
from textual.widgets import TextArea
from textual.widgets.text_area import Selection

from pentool.core.logging import get_logger
from pentool.tui.widgets.content_panel import ContentPanel
from pentool.tui.widgets.toolbar_button import ToolbarButton
from pentool.utils.parser import ParsedRequest, ParsedResponse, build_http_request

_CSS = (Path(__file__).parent / "request_editor.tcss").read_text(encoding="utf-8")

logger = get_logger(__name__)


_METHOD_COLORS = {
    "GET": "keyword",
    "POST": "string",
    "PUT": "string",
    "DELETE": "tag",
    "PATCH": "string",
    "HEAD": "keyword",
    "OPTIONS": "comment",
    "TRACE": "comment",
}

_HEADER_TOKEN = {
    "host": "function",
    "content-type": "function",
    "authorization": "tag",
    "cookie": "tag",
    "set-cookie": "tag",
    "location": "function",
    "user-agent": "comment",
    "accept": "comment",
    "accept-encoding": "comment",
    "accept-language": "comment",
    "connection": "comment",
    "referer": "comment",
    "origin": "comment",
    "content-length": "comment",
    "transfer-encoding": "comment",
    "x-frame-options": "tag",
    "x-content-type-options": "tag",
    "strict-transport-security": "tag",
}


def _build_http_highlights(text: str) -> dict:
    """Build a highlight map for raw HTTP request/response.

    Returns dict[int, list[(col_start, col_end|None, token_name)]]
    compatible with TextArea._highlights.
    """
    highlights: dict = defaultdict(list)
    lines = text.split("\n")
    in_headers = True

    for row, line in enumerate(lines):
        if in_headers and line.strip() == "":
            in_headers = False
            continue

        if in_headers:
            if row == 0:
                # Status line: method/protocol
                parts = line.split(" ", 2)
                if parts:
                    token = _METHOD_COLORS.get(parts[0].upper(), "keyword")
                    highlights[row].append((0, len(parts[0]), token))
                    if len(parts) >= 2:
                        # path — highlight query parameters as string
                        path_start = len(parts[0]) + 1
                        path = parts[1]
                        if "?" in path:
                            q = path.index("?")
                            highlights[row].append((path_start, path_start + q + 1, "comment"))
                            # key=value in query string
                            offset = path_start + q + 1
                            for pair in path[q + 1 :].split("&"):
                                if "=" in pair:
                                    k, _, v = pair.partition("=")
                                    highlights[row].append((offset, offset + len(k), "function"))
                                    highlights[row].append((offset + len(k) + 1, offset + len(pair), "string"))
                                offset += len(pair) + 1
                        else:
                            highlights[row].append((path_start, path_start + len(path), "comment"))
            else:
                # Header: Name: value
                if ":" in line:
                    name, _, value = line.partition(":")
                    token = _HEADER_TOKEN.get(name.strip().lower(), "variable")
                    highlights[row].append((0, len(name), token))
                    highlights[row].append((len(name), len(name) + 1, "operator"))
                    # Cookie/Set-Cookie: highlight key=value
                    if name.strip().lower() in ("cookie", "set-cookie"):
                        offset = len(name) + 2  # ": "
                        for pair in value.lstrip().split("; "):
                            if "=" in pair:
                                k, _, v = pair.partition("=")
                                highlights[row].append((offset, offset + len(k), "function"))
                                highlights[row].append((offset + len(k) + 1, offset + len(pair), "string"))
                            offset += len(pair) + 2
        # body — no highlights (TextArea language handles it)

    return highlights


def _select_word_at_cursor(area: TextArea) -> None:
    """Select word under cursor in TextArea (for double-click)."""
    try:
        cursor = area.cursor_location
        row, col = cursor
        lines = area.text.split("\n")
        if row >= len(lines):
            return
        line = lines[row]
        start = col
        while start > 0 and (line[start - 1].isalnum() or line[start - 1] in "_-./"):
            start -= 1
        end = col
        while end < len(line) and (line[end].isalnum() or line[end] in "_-./"):
            end += 1
        if start < end:
            area.selection = Selection((row, start), (row, end))
    except Exception as exc:
        # Double-click on a word did not select it — a small thing, but exactly
        # such "small things" make up the whole class of silent handlers.
        logger.debug("editor: word at cursor not selected: %s", exc)


# Languages supported by the built-in TextArea highlighter
_SUPPORTED_LANGS = {
    "json",
    "html",
    "xml",
    "javascript",
    "css",
    "python",
    "sql",
    "bash",
    "yaml",
    "toml",
    "markdown",
}

_HEADER_COLORS: dict[str, str] = {
    "host": "cyan",
    "content-type": "green",
    "content-length": "dim green",
    "authorization": "bold yellow",
    "cookie": "yellow",
    "set-cookie": "bold yellow",
    "location": "bold cyan",
    "server": "dim magenta",
    "date": "dim",
    "x-frame-options": "dim red",
    "x-content-type-options": "dim red",
    "strict-transport-security": "dim red",
    "access-control-allow-origin": "magenta",
    "www-authenticate": "bold red",
}
_METHOD_RICH = {
    "GET": "bold green",
    "POST": "bold yellow",
    "PUT": "bold cyan",
    "DELETE": "bold red",
    "PATCH": "bold magenta",
    "HEAD": "green",
    "OPTIONS": "dim cyan",
    "TRACE": "dim",
}


def _hl_qs(path: str) -> str:
    if "?" not in path:
        return f"[cyan]{path}[/cyan]"
    base, qs = path.split("?", 1)
    parts = []
    for pair in qs.split("&"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            parts.append(f"[cyan]{k}[/cyan][dim]=[/dim][yellow]{v}[/yellow]")
        else:
            parts.append(f"[cyan]{pair}[/cyan]")
    return f"[cyan]{base}[/cyan][dim]?[/dim]" + "[dim]&[/dim]".join(parts)


def _hl_cookie(value: str) -> str:
    parts = []
    for pair in value.split("; "):
        if "=" in pair:
            k, v = pair.split("=", 1)
            parts.append(f"[cyan]{k}[/cyan][dim]=[/dim][yellow]{v}[/yellow]")
        else:
            parts.append(f"[dim]{pair}[/dim]")
    return "[dim]; [/dim]".join(parts)


def _render_headers_rich(status_line: str, headers: dict) -> str:
    lines: list[str] = []
    if status_line.startswith("HTTP/"):
        proto, *rest = status_line.split(" ", 2)
        code = rest[0] if rest else ""
        reason = rest[1] if len(rest) > 1 else ""
        c = int(code) if code.isdigit() else 0
        cc = "bold green" if c < 300 else ("bold yellow" if c < 400 else "bold red")
        lines.append(f"[dim]{proto}[/dim] [{cc}]{code} {reason}[/{cc}]")
    else:
        parts = status_line.split(" ", 2)
        method = parts[0] if parts else ""
        path = parts[1] if len(parts) > 1 else ""
        proto = parts[2] if len(parts) > 2 else ""
        mc = _METHOD_RICH.get(method.upper(), "bold white")
        lines.append(f"[{mc}]{method}[/{mc}] {_hl_qs(path)} [dim]{proto}[/dim]")
    for name, value in headers.items():
        color = _HEADER_COLORS.get(name.lower(), "white")
        if name.lower() in ("cookie", "set-cookie"):
            lines.append(f"[{color}]{name}[/{color}][dim]:[/dim] {_hl_cookie(value)}")
        else:
            lines.append(f"[{color}]{name}[/{color}][dim]:[/dim] {value}")
    return "\n".join(lines)


def _get_content_type(headers: dict) -> str:
    """Extract Content-Type from headers (case-insensitive)."""
    for k, v in headers.items():
        if k.lower() == "content-type":
            return v
    return ""


def _detect_language(content_type: str, body: str) -> str | None:
    """Detect highlight language from Content-Type and response body."""
    ct = (content_type or "").lower()
    if "json" in ct:
        return "json"
    if "html" in ct:
        return "html"
    if "xml" in ct:
        return "xml"
    if "javascript" in ct or "ecmascript" in ct:
        return "javascript"
    if "css" in ct:
        return "css"
    if "sql" in ct:
        return "sql"
    if "yaml" in ct:
        return "yaml"
    # Detect from body (heuristic)
    body_strip = (body or "").lstrip()
    if body_strip.startswith("{") or body_strip.startswith("["):
        return "json"
    if body_strip.startswith("<html") or body_strip.startswith("<!DOCTYPE"):
        return "html"
    if body_strip.startswith("<?xml") or body_strip.startswith("<"):
        return "xml"
    return None


class _BaseHttpWidget:
    """Mixin for HTTP widgets: shared on_event (double-click / Ctrl+click), the
    `ContextMenuRequest` message and helper _set_text* methods.

    It is a **mixin**, not a `Widget` subclass, and must stay first in the bases of
    `HttpView` / `RequestEditor` / `ResponseViewer`: those panels inherit `ContentPanel`,
    and a sibling class nobody inherits from is dead code — exactly how the context menu
    and the double-click selection silently stopped working. Textual merges `DEFAULT_CSS`
    along the MRO, so the mixin keeps contributing `request_editor.tcss`.

    Subclasses must declare:
        _textarea_id: str  — id of TextArea inside compose()
    """

    DEFAULT_CSS = _CSS

    _textarea_id: str = ""  # override in subclass
    _last_click_time: float = 0.0

    class ContextMenuRequest(Message):
        """Ctrl+click — context menu request."""

        def __init__(self, screen_x: int, screen_y: int) -> None:
            super().__init__()
            self.screen_x = screen_x
            self.screen_y = screen_y

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._last_click_time = 0.0

    async def on_event(self, event: _tevents.Event) -> None:
        """Intercept Ctrl+click and double-click."""
        if isinstance(event, _tevents.MouseDown) and event.button == 1:
            now = time.monotonic()
            if not event.ctrl and (now - self._last_click_time) < 0.4:
                self._last_click_time = 0.0
                await super().on_event(event)
                try:
                    area = self.query_one(f"#{self._textarea_id}", TextArea)
                    self.call_after_refresh(_select_word_at_cursor, area)
                except NoMatches as exc:
                    # No TextArea in the tree yet (the editor is still being composed)
                    # — the double-click will not select a word.
                    logger.debug("editor: no TextArea for word select: %s", exc)
                return
            self._last_click_time = now
            if event.ctrl:
                await super().on_event(event)
                self.post_message(self.ContextMenuRequest(event.screen_x, event.screen_y))
                return
        elif isinstance(event, _tevents.MouseDown) and event.button == 3:
            await super().on_event(event)
            self.post_message(self.ContextMenuRequest(event.screen_x, event.screen_y))
            return
        await super().on_event(event)

    def _set_text_with_lang(self, text: str, lang: str | None) -> None:
        try:
            area = self.query_one(f"#{self._textarea_id}", TextArea)
            area.language = lang if lang in _SUPPORTED_LANGS else None
            area.load_text(text)
        except Exception as exc:
            # The text never reached the editor — a request loaded from Proxy/Repeater
            # simply will not appear; this is the most noticeable of the losses here.
            logger.debug("editor: text with language %r not set: %s", lang, exc)

    def _set_text(self, text: str) -> None:
        try:
            area = self.query_one(f"#{self._textarea_id}", TextArea)
            area.language = None
            area.load_text(text)
        except Exception as exc:
            logger.debug("editor: text not set: %s", exc)


def visualize_special_chars(text: str) -> str:
    """Replace \\r and \\n with the literal strings \\r\\n / \\n, keeping the real \\n for line breaks.

    Shared between Repeater and Proxy (Intercept) "Special chars" toggle buttons.
    """
    result = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\r" and i + 1 < len(text) and text[i + 1] == "\n":
            result.append("\\r\\n\n")
            i += 2
        elif ch == "\r":
            result.append("\\r\n")
            i += 1
        elif ch == "\n":
            result.append("\\n\n")
            i += 1
        else:
            result.append(ch)
            i += 1
    return "".join(result)


def decode_special_chars(text: str) -> str:
    """Inverse of `visualize_special_chars` — turns literal \\r\\n/\\n back into real control chars."""
    lines = text.split("\n")
    result = []
    for i, line in enumerate(lines):
        if line.endswith("\\r\\n"):
            result.append(line[:-4] + "\r\n")
        elif line.endswith("\\r"):
            result.append(line[:-2] + "\r")
        elif line.endswith("\\n"):
            result.append(line[:-2] + "\n")
        else:
            if i < len(lines) - 1:
                result.append(line + "\n")
            else:
                result.append(line)
    return "".join(result)


def _build_body_highlights(body_lines: list[str], lang: str, start_row: int) -> dict[int, list]:
    """Build _highlights entries for body lines with HTML/JSON/XML token colors.

    Returns a dict (row → [(col_start, col_end, token)]) that can be merged
    into an existing highlights dict.
    """
    hl: dict = defaultdict(list)
    if lang == "html":
        import re as _re

        for bi, bline in enumerate(body_lines):
            row = start_row + bi
            # Highlight tags: <tagname ...>
            for m in _re.finditer(r"(</?)([\w-]+)([^>]*)(/?>)", bline):
                hl[row].append((m.start(1), m.end(1), "operator"))  # <
                hl[row].append((m.start(2), m.end(2), "tag"))  # tagname
                # attributes inside the tag
                attr_re = _re.finditer(r'([\w-]+)(=)(["\'])(.*?)(\3)', m.group(3))
                attr_offset = m.start(3)
                for am in attr_re:
                    hl[row].append((attr_offset + am.start(1), attr_offset + am.end(1), "function"))  # attr name
                    hl[row].append((attr_offset + am.start(2), attr_offset + am.end(2), "operator"))  # =
                    hl[row].append((attr_offset + am.start(3), attr_offset + am.end(3), "string"))  # quote
                    hl[row].append((attr_offset + am.start(4), attr_offset + am.end(4), "string"))  # value
                    hl[row].append((attr_offset + am.start(5), attr_offset + am.end(5), "string"))  # quote
                hl[row].append((m.start(4), m.end(4), "operator"))  # >
    elif lang == "json":
        # Highlight JSON keys via regex
        import re as _re

        for bi, bline in enumerate(body_lines):
            row = start_row + bi
            for m in _re.finditer(r'("(?:[^"\\]|\\.)*")\s*:', bline):
                hl[row].append((m.start(1), m.end(1), "function"))  # key
    elif lang == "xml":
        import re as _re

        for bi, bline in enumerate(body_lines):
            row = start_row + bi
            for m in _re.finditer(r"(</?)([\w:-]+)([^>]*)(/?>)", bline):
                hl[row].append((m.start(1), m.end(1), "operator"))
                hl[row].append((m.start(2), m.end(2), "tag"))
                attr_re = _re.finditer(r'([\w:-]+)(=)(["\'])(.*?)(\3)', m.group(3))
                attr_offset = m.start(3)
                for am in attr_re:
                    hl[row].append((attr_offset + am.start(1), attr_offset + am.end(1), "function"))
                    hl[row].append((attr_offset + am.start(2), attr_offset + am.end(2), "operator"))
                    hl[row].append((attr_offset + am.start(3), attr_offset + am.end(3), "string"))
                    hl[row].append((attr_offset + am.start(4), attr_offset + am.end(4), "string"))
                    hl[row].append((attr_offset + am.start(5), attr_offset + am.end(5), "string"))
                hl[row].append((m.start(4), m.end(4), "operator"))
    return hl


def _load_into_textarea(area: TextArea, text: str, highlight_terms: list[str] | None = None) -> None:
    normalized = text.replace("\r\n", "\n")
    area.language = None
    area.load_text(normalized)
    hl = defaultdict(list, _build_http_highlights(normalized))

    if highlight_terms:
        lines = normalized.split("\n")
        for row, line in enumerate(lines):
            for term in highlight_terms:
                if not term:
                    continue
                start = 0
                while True:
                    idx = line.find(term, start)
                    if idx < 0:
                        break
                    hl[row].append((idx, idx + len(term), "tag"))
                    start = idx + len(term)

    area._highlights = hl
    area._line_cache.clear()
    area.refresh()


class HttpView(_BaseHttpWidget, ContentPanel):
    """Read-only viewer of HTTP request or response.

    Inherits ContentPanel: header + buttons in the panel, TextArea inside.
    Header highlighting goes through _highlights; body through the built-in highlighter.
    """

    _textarea_id = "cp-body-widget"

    def __init__(
        self,
        title: str = "",
        *,
        role: str = "text-readonly",
        **kwargs,
    ) -> None:
        super().__init__(
            title=title,
            widget_type="textarea",
            textarea_read_only=True,
            role=role,
            **kwargs,
        )

    def compose(self) -> ComposeResult:
        """HttpView does not override compose — it uses ContentPanel.compose.

        Double-click word select and the Ctrl/right-click context menu come from
        `_BaseHttpWidget.on_event` in the bases.
        """
        yield from ContentPanel.compose(self)

    def load_raw_http(self, text: str, highlight_terms: list[str] | None = None) -> None:
        if not text or not text.strip():
            self.clear()
            return
        try:
            area = self.query_one("#cp-body-widget", TextArea)
            _load_into_textarea(area, text, highlight_terms)
        except Exception:
            # The panel is asked to show a request/response and did not: the screen
            # keeps the previous content under the new header.
            logger.warning("editor: raw HTTP not loaded into panel", exc_info=True)

    def clear(self) -> None:
        """Clear the content."""
        try:
            area = self.query_one("#cp-body-widget", TextArea)
            area.load_text("")
        except Exception as exc:
            # The panel is asked to clear (e.g. when a new request is sent),
            # but it keeps the previous content.
            logger.debug("editor: panel not cleared: %s", exc)


class RequestEditor(_BaseHttpWidget, ContentPanel):
    """Editable HTTP request field with header and body highlighting.

    Inherits ContentPanel: header + buttons + TextArea.
    Supports beautify, special chars, show_line_numbers.
    """

    _textarea_id = "cp-body-widget"

    def __init__(
        self,
        label: str = "Request",
        *,
        read_only: bool = False,
        role: str = "request-editable",
        **kwargs,
    ) -> None:
        super().__init__(
            title=label,
            widget_type="textarea",
            textarea_read_only=read_only,
            textarea_soft_wrap=False,
            role=role,
            **kwargs,
        )
        self._label = label
        self._read_only = read_only
        self._raw_full: str = ""
        self._headers_part: str = ""
        self._special_chars_mode: bool = False

    def compose(self) -> ComposeResult:
        yield from ContentPanel.compose(self)

    def load_request(self, req: ParsedRequest) -> None:
        raw = build_http_request(req)
        self.load_raw(raw)

    def load_raw(self, text: str) -> None:
        normalized = text.replace("\r\n", "\n")
        self._raw_full = text
        self._special_chars_mode = False

        # Determine body highlight language
        if "\n\n" in normalized:
            headers_part, body = normalized.split("\n\n", 1)
            self._headers_part = headers_part
        else:
            headers_part, body = normalized, ""
            self._headers_part = headers_part

        headers: dict[str, str] = {}
        for line in headers_part.split("\n")[1:]:
            if ":" in line:
                name, _, value = line.partition(":")
                headers[name.strip()] = value.strip()
        _detect_language(_get_content_type(headers), body)

        try:
            area = self.query_one("#cp-body-widget", TextArea)
            area.language = None
            area.load_text(normalized)
            # A document loaded from outside (tab restore, "send to Repeater") has
            # no user edits to step back to: without this the tab label started with
            # a step count produced by the load itself (BUG-35).
            try:
                area.history.clear()
            except Exception:  # noqa: BLE001  # logging-ok: the count is cosmetic, the text is loaded
                logger.debug("editor: undo history not reset after load", exc_info=True)
            # Apply HTTP header highlighting on top of text
            area._highlights = defaultdict(list, _build_http_highlights(normalized))
            area._line_cache.clear()
            area.refresh()
        except Exception:
            # `_raw_full` is already assigned, so get_text() will return the new
            # text while the screen shows the old one — a mismatch between what is
            # visible and what will be sent to the server. That is a bug, not cosmetics.
            logger.error("editor: raw request not loaded into editor", exc_info=True)

    def get_text(self) -> str:
        try:
            raw_area = self.query_one("#cp-body-widget", TextArea).text
        except NoMatches as exc:
            # Return an empty string — the caller will send an empty request, and
            # the log will show that there was no editor, rather than that the
            # user typed nothing.
            logger.debug("editor: get_text found no editor: %s", exc)
            raw_area = ""

        if self._special_chars_mode:
            return self._decode_special_chars(raw_area)
        return raw_area

    @staticmethod
    def _decode_special_chars(text: str) -> str:
        return decode_special_chars(text)

    def clear(self) -> None:
        self._raw_full = ""
        self._headers_part = ""
        self._special_chars_mode = False
        # `load_raw("")` is the one path that resets the TextArea, the language and the
        # HTTP highlights together. The old code called `self._set_text("")`, which lives
        # on `_BaseHttpWidget` — a sibling, not a base — so Clear raised AttributeError.
        self.load_raw("")

    @on(ToolbarButton.Pressed, "#cp-btn-special")
    def _on_special_chars(self, event: ToolbarButton.Pressed) -> None:
        """Toggle display of \\r\\n special characters."""
        btn = event.button
        self._special_chars_mode = not self._special_chars_mode
        if self._special_chars_mode:
            btn.label = "¶"
            btn.add_class("warn")
        else:
            btn.label = "⏎"
            btn.remove_class("warn")
        self._apply_special_chars()

    def _apply_special_chars(self) -> None:
        """Apply/remove special char visualization in the editor."""
        try:
            area = self.query_one("#cp-body-widget", TextArea)
        except NoMatches as exc:
            # The "Special" button will not toggle the mode: there is no editor.
            logger.debug("editor: special-chars toggle found no editor: %s", exc)
            return
        raw = self._raw_full or area.text
        if self._special_chars_mode:
            from pentool.tui.widgets.request_editor import visualize_special_chars

            displayed = visualize_special_chars(raw)
            area.load_text(displayed)
        else:
            decoded = decode_special_chars(area.text)
            area.load_text(decoded)
        # Restore syntax highlighting after load_text (it gets reset)
        try:
            from collections import defaultdict

            area._highlights = defaultdict(list, _build_http_highlights(raw))
            area._line_cache.clear()
            area.refresh()
        except Exception as exc:
            # The text is toggled, but the highlighting is from the previous view:
            # colors shift relative to the lines, which reads as corruption.
            logger.debug("editor: highlighting not restored after special-chars toggle: %s", exc)

    def beautify_body(self) -> bool:
        """Pretty-print the body (JSON or XML) in place, preserving headers.

        Returns True if the body was reformatted, False if it was left
        unchanged (unknown/invalid format, or no body present).
        """
        try:
            area = self.query_one("#cp-body-widget", TextArea)
        except NoMatches as exc:
            # Beautify returns False — the caller will print "no valid JSON/XML",
            # even though the cause is different.
            logger.debug("editor: beautify found no editor: %s", exc)
            return False

        text = area.text
        normalized = text.replace("\r\n", "\n")
        if "\n\n" in normalized:
            headers_part, body = normalized.split("\n\n", 1)
        else:
            headers_part, body = normalized, ""

        if not body.strip():
            return False

        pretty = _beautify_text(body)
        if pretty is None:
            return False

        new_text = f"{headers_part}\n\n{pretty}"
        self.load_raw(new_text)
        return True


def _beautify_text(body: str) -> str | None:
    """Try to pretty-print `body` as JSON, then XML. Returns None on failure."""
    stripped = body.strip()
    if not stripped:
        return None

    # Try JSON first
    try:
        import json

        parsed = json.loads(stripped)
        return json.dumps(parsed, indent=2, ensure_ascii=False)
    except Exception as exc:
        # Main and expected path: the body is not JSON — try XML below.
        # The log line is needed so "not JSON" is not confused with a json error.
        logger.debug("editor: body is not JSON, trying XML: %s", exc)

    # Try XML
    if stripped.startswith("<"):
        try:
            import xml.dom.minidom as minidom

            dom = minidom.parseString(stripped)
            pretty = dom.toprettyxml(indent="  ")
            # minidom adds an extra XML declaration + blank lines — clean up
            lines = [line for line in pretty.split("\n") if line.strip()]
            return "\n".join(lines)
        except Exception as exc:
            # The start looks like XML, but parsing failed — the body stays as it
            # is. This is still "nothing to format", but for a different reason.
            logger.debug("editor: body looks like XML but is not well-formed: %s", exc)

    return None


class ResponseViewer(_BaseHttpWidget, ContentPanel):
    """HTTP response viewer panel with header and body highlighting.

    Inherits ContentPanel: header + buttons + TextArea.
    load_response() updates the header (status + Content-Type + size).
    Body highlighting goes through _build_http_highlights.
    """

    _textarea_id = "cp-body-widget"

    def __init__(
        self,
        label: str = "Response",
        *,
        role: str = "text-readonly",
        **kwargs,
    ) -> None:
        super().__init__(
            title=label,
            widget_type="textarea",
            textarea_read_only=True,
            textarea_soft_wrap=False,
            role=role,
            **kwargs,
        )
        self._label = label

    def compose(self) -> ComposeResult:
        yield from ContentPanel.compose(self)

    def load_response(self, resp: ParsedResponse, *, highlight_terms: list[str] | None = None) -> None:
        """Display ParsedResponse: raw HTTP with headers+body highlighting.

        ``highlight_terms`` marks the configured payload prefix in the body (BUG-36);
        the view then jumps to its first occurrence so a reflection is found at once.
        """
        body = resp.body or ""

        status_line = f"HTTP/1.1 {resp.status} {resp.reason}"
        headers_str = "\r\n".join(f"{k}: {v}" for k, v in resp.headers.items())
        raw = f"{status_line}\r\n{headers_str}\r\n\r\n{body}"

        # Update label: status + size
        try:
            size = len(body.encode("utf-8", errors="replace"))
            size_str = f"{size} B" if size < 1024 else f"{size // 1024} KB"
            ct = _get_content_type(resp.headers)
            lang = _detect_language(ct, body)
            lang_str = f"  [{lang}]" if lang else ""
            label_text = f"{self._label}  ·  {resp.status} {resp.reason}  ·  {size_str}{lang_str}"
            self.set_title(label_text)
        except Exception:
            # The panel header stays as it was — i.e. it shows the status and size
            # of the previous response under the new body.
            logger.warning("editor: response label not updated", exc_info=True)

        try:
            area = self.query_one("#cp-body-widget", TextArea)
            normalized = raw.replace("\r\n", "\n")

            # Always load with language=None — highlighting is via _highlights only.
            area.language = None
            area.load_text(normalized)

            hl: dict = defaultdict(list, _build_http_highlights(normalized))

            # When the body is html/json/xml, add body-line highlighting.
            if lang in ("html", "json", "xml") and "\n\n" in normalized:
                head_part, body_part = normalized.split("\n\n", 1)
                if body_part.strip():
                    body_lines_start = normalized.count("\n", 0, normalized.index("\n\n")) + 2
                    body_lines = body_part.split("\n")
                    body_hl = _build_body_highlights(body_lines, lang, body_lines_start)
                    for row, entries in body_hl.items():
                        hl[row].extend(entries)

            if highlight_terms:
                for row, line in enumerate(normalized.split("\n")):
                    for term in highlight_terms:
                        if not term:
                            continue
                        start = 0
                        while True:
                            idx = line.find(term, start)
                            if idx < 0:
                                break
                            hl[row].append((idx, idx + len(term), "tag"))
                            start = idx + len(term)

            area._highlights = hl
            area._line_cache.clear()
            area.refresh()
        except Exception:
            # The response arrived and is written to the panel, but the highlighting
            # (and possibly the text) was not applied — the panel shows the old response.
            logger.warning("editor: response not rendered in panel", exc_info=True)

    def load_raw(self, text: str) -> None:
        self._reset_label()
        try:
            area = self.query_one("#cp-body-widget", TextArea)
            _load_into_textarea(area, text)
        except Exception:
            # The raw response text is not shown — the previous one stayed on screen.
            logger.warning("editor: raw response text not loaded", exc_info=True)

    def clear(self) -> None:
        self._reset_label()
        try:
            area = self.query_one("#cp-body-widget", TextArea)
            area.load_text("")
        except Exception as exc:
            # The panel is asked to clear, but the previous response stays in it.
            logger.debug("editor: response panel not cleared: %s", exc)

    def beautify_body(self) -> bool:
        """Pretty-print the displayed response body (JSON or XML) in place,
        preserving the status line + headers. Mirrors RequestEditor.beautify_body()
        so the Repeater "Beautify" button can format both panels.

        Returns True if the body was reformatted, False if left unchanged
        (unknown/invalid format, or no body present).
        """
        try:
            area = self.query_one("#cp-body-widget", TextArea)
        except NoMatches as exc:
            # We return False as "nothing to format", even though the reasons differ.
            logger.debug("editor: response beautify found no editor: %s", exc)
            return False

        text = area.text
        normalized = text.replace("\r\n", "\n")
        if "\n\n" in normalized:
            head_part, body = normalized.split("\n\n", 1)
        else:
            head_part, body = normalized, ""

        if not body.strip():
            return False

        pretty = _beautify_text(body)
        if pretty is None:
            return False

        new_text = f"{head_part}\n\n{pretty}"
        _load_into_textarea(area, new_text)
        return True

    def _reset_label(self) -> None:
        try:
            self.set_title(self._label)
        except Exception as exc:
            # The header keeps the old status and size — after clear() the panel is
            # labelled with a response it no longer contains.
            logger.debug("editor: label not reset: %s", exc)
