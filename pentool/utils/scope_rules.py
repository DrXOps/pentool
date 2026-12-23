"""URL authority/scope matching for scan PIPE-4 (Option A, fail-closed)."""

from __future__ import annotations

from urllib.parse import urlsplit


def url_authority(url: str) -> tuple[str, int | None]:
    """Return (lowercase hostname, port) with http/https default ports."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None and host:
        scheme = parsed.scheme.lower()
        port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return host, port


def url_in_scope(url: str, rules: list[str]) -> bool:
    """True when url matches an explicit scope rule; empty rules fail closed."""
    host, port = url_authority(url)
    if not host or not rules:
        return False
    for raw in rules:
        rule = str(raw).lower().strip()
        if not rule:
            continue
        if rule.startswith("*."):
            rest = rule[2:]
            if ":" in rest:
                continue
            if host == rest or host.endswith("." + rest):
                return True
            continue
        rule_host, sep, rule_port = rule.partition(":")
        if rule_host != host:
            continue
        if not sep:
            return True
        if rule_port.isdigit() and port == int(rule_port):
            return True
    return False
