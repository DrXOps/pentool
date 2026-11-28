#!/usr/bin/env bash
# Local diagnostic helper: Intruder auto-mark, payload menu, smart generation.
set -uo pipefail
cd /mnt/d/PROJECTS/pentool || exit 1
F=pentool/tui/screens/intruder/screen.py
echo '=== auto-mark code ==='
grep -n 'auto.mark\|auto_mark\|AutoMark\|mark_params\|_mark' "$F" | head -30
echo '=== payload menu/buttons ==='
grep -n 'btn-payload\|payload-buttons\|BTN_PAYLOAD\|smart' "$F" | head -40
