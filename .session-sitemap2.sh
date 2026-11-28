#!/usr/bin/env bash
# Local diagnostic helper: sitemap write paths.
set -uo pipefail
cd /mnt/d/PROJECTS/pentool || exit 1
echo '=== sitemap writes in tui/services/api ==='
grep -rn --include='*.py' 'sitemap\.\(add\|set_in_scope\|save\)\|SiteMap(' pentool | grep -v __pycache__ | head -25
echo '=== ProxyRequestDone handler ==='
grep -n 'on_proxy_request_done' -A 30 pentool/tui/app.py | head -40
echo '=== _add_raw_to_target definition ==='
grep -n 'def _add_raw_to_target' -A 25 pentool/tui/app.py | head -30
