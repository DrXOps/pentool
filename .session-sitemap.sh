#!/usr/bin/env bash
# Local diagnostic helper: sitemap population and dashboard proxy status.
set -uo pipefail
cd /mnt/d/PROJECTS/pentool || exit 1
echo '=== who adds to the site map ==='
grep -rn --include='*.py' 'add_request_from_proxy\|add_url\|sitemap' pentool/tui pentool/services pentool/api pentool/modules | grep -v __pycache__ | head -25
echo '=== dashboard proxy status ==='
grep -rn --include='*.py' 'proxy_running\|is_running\|stopped\|running' pentool/tui/screens/dashboard/screen.py | head -25
