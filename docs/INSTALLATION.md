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

## Optional: AI/ML Assistant

Pentool can use a local LLM to help with scanning (picking checks, bypassing WAF,
finding non-obvious endpoints). The local ML sidecar ships as the separate
`pentool-ml` package:

```bash
pip install pentool-ml
pentool ai setup    # downloads the GGUF model and checks the ML backend
pentool ai start    # starts the local ML backend (HTTP on 127.0.0.1)
pentool ai status   # shows ML backend state, port, model path and health
```

Legacy stdio server packages are deprecated and are not installed or required at runtime.
Model weights are distributed separately from the public code and are optional: without
model files AI tools degrade gracefully and scans continue without AI.

When AI is enabled (Settings → AI), the Dashboard shows an AI status LED
(`RUNNING` / `READY` / `OFF`), and the Target module's `🤖 Use AI` crawl checkbox
adds AI-suggested endpoints after an ordinary crawl.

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
- **Docker** (stdio transport): run with `-i` and **without** `-t` (tags: `1.0.3`, `1`,
  `latest`):

  ```bash
  docker run -i --rm \
    -v "$PWD/projects:/data" \
    -v "$HOME/.pentool/license.dat:/run/secrets/pentool-license:ro" \
    ghcr.io/drxops/pentool-mcp:1.0.3 \
    serve --project /data/pentool.db --read-only --export-dir /data/exports
  ```

  License files are mounted read-only; keys are never written into manifests.
- **Browser**: Lightpanda JS rendering is Linux/WSL only; on Windows/macOS
  `pentool-mcp browser status` reports `unavailable (platform)` and plain HTTP
  fallback is used. `pentool-ml` is the local AI sidecar; model weights are private
  and optional (AI degrades gracefully without them).

---

## Next Steps

- Read [Quick Start Guide](QUICKSTART.md)
- Configure your first project
- Join [Telegram community](https://t.me/sudores)

---

**Need help?** Open an issue on [GitHub](https://github.com/DrXOps/pentool/issues)
