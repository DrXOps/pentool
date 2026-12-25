# 📦 Pentool Installation Guide

Complete installation instructions for all platforms.

---

## System Requirements

### Minimum
- Python 3.10 or higher
- 512 MB RAM
- 100 MB disk space
- Linux, macOS, or Windows

### Recommended
- Python 3.11+
- 2 GB RAM
- 500 MB disk space (with history)
- Modern terminal with Unicode support

---

## Installation Methods

### Method 1: uv tool (Recommended)

[uv](https://docs.astral.sh/uv/) installs pentool in an isolated environment —
no virtual environment setup, no conflicts with system Python.

```bash
# Install uv (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh   # Linux/macOS
# Windows: winget install --id=astral-sh.uv -e

# Install pentool
uv tool install pentool

# Verify
pentool --version
```

### Method 2: pip (Alternative)

```bash
# Create virtual environment (recommended to avoid conflicts)
python3 -m venv pentool-env
source pentool-env/bin/activate  # Linux/macOS
# or
pentool-env\Scripts\activate     # Windows

# Install
pip install pentool

# Verify
pentool --version
```

### Method 3: From Source (Development)

```bash
# Clone repository
git clone https://github.com/DrXOps/pentool.git
cd pentool

# Install uv (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install all dependencies (uv creates .venv automatically)
uv sync

# Verify
uv run pentool --version
```

---

---

## Platform-Specific Instructions

### Linux (Ubuntu/Debian)

```bash
# Install system Python (if needed)
sudo apt update
sudo apt install python3

# Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install pentool
uv tool install pentool

# Run
pentool
```

### macOS

```bash
# Install Homebrew (if not installed)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# Install uv via Homebrew
brew install uv
# or directly:
# curl -LsSf https://astral.sh/uv/install.sh | sh

# Install pentool
uv tool install pentool

# Run
pentool
```

### Windows

```powershell
# Install uv
winget install --id=astral-sh.uv -e
# or via PowerShell:
# powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# Install pentool
uv tool install pentool

# Run
pentool
```

---

## Development Installation

For contributing to Pentool:

```bash
# Clone with dev dependencies
git clone https://github.com/DrXOps/pentool.git
cd pentool

# Install uv (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install project + all dev tools (.venv is created automatically)
uv sync

# Install pre-commit hooks
uv run pre-commit install

# Run tests
uv run pytest tests/unit/

# Run with coverage
uv run pytest tests/ --cov=pentool --cov-report=html
```

### WSL / Linux local checkout (split layout)

Since the MCP split, the `pentool/` checkout contains the app (TUI/CLI) and the sibling
`pentool-core/` checkout provides the shared backend. `uv sync` needs the core checkout at
`./pentool-core` (the CI workspace layout). A stale pre-split `.venv` (editable `pentool 0.6.x`
without `pentool-core`) fails with `ModuleNotFoundError: No module named 'pentool'`.

```bash
cd /mnt/c/Users/DocX/Projects/pentool
# Recreate .venv + link core + install PRO overlay + verify (recommended)
bash scripts/dev-setup-wsl.sh

# Manual equivalent:
ln -sfn ../pentool-core pentool-core   # uv path source (gitignored)
rm -rf .venv
uv sync --frozen --no-editable         # installs pentool + pentool-core into .venv
mkdir -p ~/.pentool/pro
cp -R pro/pentool ~/.pentool/pro/pentool
cp -R pro/codeenigma_runtime ~/.pentool/pro/codeenigma_runtime
source .venv/bin/activate
pentool --version && pentool --help
```

If `uv` is not installed in WSL, install it (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
or use the pip fallback in the script (`pip install ../pentool-core` then `pip install .`).
Run tests from the checkout with the sibling core on `PYTHONPATH`:

```bash
PYTHONPATH="$PWD:$PWD/pentool-core:$PWD/pro" uv run pytest tests/unit/ -q
```

`pentool-mcp` stays an independent package (`uv tool install pentool-mcp`), not required for
the TUI.

---

## Dependencies

Pentool installs these automatically:

### Core Dependencies
- `textual>=8.0.0` — TUI framework
- `aiohttp>=3.9.0` — Async HTTP client
- `aiosqlite>=0.19.0` — Async SQLite
- `cryptography>=41.0.0` — SSL/TLS support
- `click>=8.1.0` — CLI framework
- `pyyaml>=6.0` — Config files

### Optional Dependencies
- `pytest` — Testing (dev)
- `pytest-asyncio` — Async tests (dev)
- `pytest-cov` — Coverage (dev)

---

## Troubleshooting

### ImportError: No module named 'textual'

```bash
uv tool upgrade pentool   # upgrades pentool and its dependencies
# or with pip:
pip install --upgrade textual
```

### Permission denied

```bash
# Use uv tool install — it never touches system Python
uv tool install pentool

# Or with pip: use a virtual environment
python3 -m venv venv
source venv/bin/activate
pip install pentool
```

### Command not found: pentool

After `uv tool install`, ensure `~/.local/bin` is on your PATH:

```bash
# Linux/macOS — add to ~/.bashrc or ~/.zshrc
export PATH="$HOME/.local/bin:$PATH"

# Or let uv manage it:
uv tool update-shell
```

### SSL certificate verify failed

```bash
# With uv:
uv tool install pentool --no-cache

# With pip:
pip install --trusted-host pypi.org --trusted-host files.pythonhosted.org pentool
```

### Performance issues

```bash
export PENTOOL_BUFFER_SIZE=8192
pentool
```

---

## Updating

### uv install

```bash
uv tool upgrade pentool
```

### pip install

```bash
pip install --upgrade pentool
```

### Source install

```bash
cd pentool
git pull
uv sync
```

---

## Uninstallation

### uv tool

```bash
uv tool uninstall pentool
```

### pip

```bash
pip uninstall pentool
```

### Remove all data

```bash
rm -rf ~/.config/pentool        # Config
rm -rf ~/.local/share/pentool   # Projects
```

---

## Docker

Pentool provides a multi-stage Docker image based on `python:3.12-slim`.
Includes Lightpanda for JS crawling.

```bash
# Build
docker build -t pentool .

# Run headless scan (CI/CD)
docker run --rm pentool --url https://example.com --headless --output /tmp/report.json

# Run with TUI
docker run -it --rm -p 8080:8080 pentool

# Docker Compose
docker compose up
```

See [CI/CD Guide](CI_CD.md) for GitHub Actions and GitLab CI examples.

### Agent MCP: native / WSL2 / Docker

The Agent MCP server and skills live in the separate `pentool-mcp` package (47 tools over
stdio, read-only by default):

```bash
uv tool install pentool-mcp
pentool-mcp install --harness claude-code --dir .   # or: cursor | codex | dsh | auto
```

- **Harnesses (4)**: `claude-code` (`.claude/skills/` + `.mcp.json`), `cursor`
  (`.cursor/rules/*.mdc` + `.cursor/mcp.json`), `codex` (`AGENTS.md` block + `.codex/mcp.json`),
  `dsh` (`pentool/skills/` + `.mcp.json`); `--harness auto` detects the client.
- **Skills (4)**: `pentool-recon`, `pentool-scan`, `pentool-proxy`, `pentool-report`. Built-in
  docs tools: `docs_list`, `docs_search`, `docs_read` (offline docs corpus).
- **Native Linux/macOS** (and native Windows core-only, without JS rendering):
  `.mcp.json` uses `pentool-mcp serve --project <abs path> --read-only`.
- **Windows via WSL2**: `pentool-mcp install --harness claude-code --dir <project> --mode wsl`
  (or `scripts/install.ps1 -Mode wsl -ProjectDir C:\\path`) writes a `wsl.exe -e bash -lc`
  command with `/mnt/c/...` paths.
- **Docker** (stdio transport): run with `-i` and **without** `-t` (tags: `1.0.4`, `1`,
  `latest`):

  ```bash
  docker run -i --rm \
    -v "$PWD/projects:/data" \
    -v "$HOME/.pentool/license.dat:/run/secrets/pentool-license:ro" \
    ghcr.io/drxops/pentool-mcp:1.0.4 \
    serve --project /data/pentool.db --read-only --export-dir /data/exports
  ```

  License files are mounted read-only; keys are never written into manifests.
- **Browser**: Lightpanda JS rendering is Linux/WSL only; on Windows/macOS
  `pentool-mcp browser status` reports `unavailable (platform)` and plain HTTP
  fallback is used.

---

## Next Steps

- Read [Quick Start Guide](QUICKSTART.md)
- Configure your first project
- Join [Telegram community](https://t.me/sudores)

---

**Need help?** Open an issue on [GitHub](https://github.com/DrXOps/pentool/issues)
