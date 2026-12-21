#!/usr/bin/env bash
# Idempotently enable kitty remote control + dynamic background opacity
# so Pentool's F3 (window transparency) can act on the kitty window.
# Run from WSL: bash /mnt/c/Users/DocX/Projects/pentool/scripts/setup-kitty-opacity.sh
set -euo pipefail

CONF="${KITTY_CONFIG:-$HOME/.config/kitty/kitty.conf}"
mkdir -p "$(dirname "$CONF")"
touch "$CONF"

add_line() {
  local line="$1"
  if ! grep -qxF "$line" "$CONF"; then
    printf '%s\n' "$line" >> "$CONF"
    echo "added: $line"
  else
    echo "present: $line"
  fi
}

add_line "allow_remote_control socket-only"
add_line "dynamic_background_opacity yes"

if ! grep -q '^# pentool window opacity' "$CONF"; then
  echo "kitty.conf updated: restart kitty, then press F3 in Pentool"
else
  echo "kitty.conf already marked for pentool"
fi
