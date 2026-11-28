"""Session helper: replace the remaining Russian owner quotes in test docstrings."""

from __future__ import annotations

from pathlib import Path

ROOT = Path("/mnt/d/PROJECTS/pentool")

REPLACEMENTS = {
    "tests/unit/tui/test_dashboard_proxy_state.py": [
        (
            'The owner: "на дашборде прокси стоппед, а по факту включен." `update_proxy_status` is pushed',
            "The owner saw the dashboard claim the proxy was stopped while it was actually running. "
            "`update_proxy_status` is pushed",
        )
    ],
    "tests/unit/tui/test_intruder_auto_mark_headers.py": [
        (
            'The owner: "Автомарк маркирует хост - а не должен." Auto-mark wrapped *every* header value,',
            "The owner reported that auto-mark marks the host, which it must not do. "
            "Auto-mark wrapped *every* header value,",
        )
    ],
    "tests/unit/tui/test_sitemap_without_target.py": [
        (
            'The owner: "Сайтмап не пополняется?" Captured requests reached the map only through',
            "The owner reported that the site map does not fill up. Captured requests reached the map only through",
        )
    ],
}

for relative, pairs in REPLACEMENTS.items():
    path = ROOT / relative
    text = path.read_text(encoding="utf-8")
    for old, new in pairs:
        if old not in text:
            raise SystemExit(f"{relative}: pattern not found:\n{old[:120]}")
        text = text.replace(old, new, 1)
    path.write_text(text, encoding="utf-8")
    print("patched", relative)
