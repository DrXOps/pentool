#!/usr/bin/env bash
# Local development setup for a Linux/WSL checkout of the split pentool layout.
# - links the sibling pentool-core checkout into ./pentool-core (uv path source)
# - rebuilds stale pre-split .venv (editable pentool 0.6.x, missing core)
# - installs PRO overlay into ~/.pentool/pro from the private submodule
# - verifies CLI and imports
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CORE="${PENTOOL_CORE_DIR:-$(cd "$ROOT/.." && pwd)/pentool-core}"
if [ ! -f "$CORE/pyproject.toml" ]; then
  echo "error: pentool-core checkout not found at $CORE (set PENTOOL_CORE_DIR)" >&2
  exit 1
fi

if [ ! -e "$ROOT/pentool-core" ]; then
  ln -sfn "$CORE" "$ROOT/pentool-core"
fi

if ! grep -qx '/pentool-core/' .gitignore 2>/dev/null; then
  printf '\n# Local dev link to sibling pentool-core (scripts/dev-setup-wsl.sh)\n/pentool-core/\n' >> .gitignore
fi

needs_rebuild=0
if [ ! -x .venv/bin/python ] || ! .venv/bin/python -c "import pentool" >/dev/null 2>&1; then
  needs_rebuild=1
fi
if grep -qs "__editable__.pentool-0.6" .venv/lib/python*/site-packages/*.pth 2>/dev/null; then
  needs_rebuild=1
fi

if [ "$needs_rebuild" -eq 1 ]; then
  if command -v uv >/dev/null 2>&1; then
    echo "Rebuilding .venv with: uv sync --frozen --no-editable"
    rm -rf .venv
    uv sync --frozen --no-editable
  else
    echo "uv not found; rebuilding .venv with python3 -m venv + pip"
    rm -rf .venv
    python3 -m venv .venv
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install "$CORE"
    .venv/bin/python -m pip install .
  fi
fi

if [ -d pro/pentool ]; then
  mkdir -p "$HOME/.pentool/pro"
  rm -rf "$HOME/.pentool/pro/pentool" "$HOME/.pentool/pro/codeenigma_runtime"
  cp -R pro/pentool "$HOME/.pentool/pro/pentool"
  if [ -d pro/codeenigma_runtime ]; then
    cp -R pro/codeenigma_runtime "$HOME/.pentool/pro/codeenigma_runtime"
  fi
fi

# shellcheck disable=SC1091
source .venv/bin/activate
python -c "import pentool, pentool.__main__, pentool.core.config; print('pentool', pentool.__version__)"
pentool --version
pentool --help >/dev/null
echo "OK: pentool dev environment ready."
