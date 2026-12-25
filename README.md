# ⚡ Pentool — AI-Powered Web Pentesting, Right in Your Terminal

> **Fast, easy, lightweight.** An AI assistant drives your pentest in the terminal —
> picks the right checks, bypasses WAF, finds hidden endpoints. No heavy IDE, no lag.

[![PyPI version](https://img.shields.io/pypi/v/pentool)](https://pypi.org/project/pentool/)
[![Python versions](https://img.shields.io/pypi/pyversions/pentool)](https://pypi.org/project/pentool/)
[![CI](https://github.com/DrXOps/pentool/actions/workflows/tests.yml/badge.svg)](https://github.com/DrXOps/pentool/actions)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](LICENSE)
[![Downloads](https://img.shields.io/pypi/dm/pentool)](https://pypi.org/project/pentool/)

🌐 **Languages:** [English](README.md) · [Русский](docs/i18n/ru/README.md) · [中文](docs/i18n/zh/README.md) · [हिन्दी](docs/i18n/hi/README.md)

---

Pentool is a **terminal-based (TUI) security tool** for penetration testers and security
researchers. It combines HTTP interception, vulnerability scanning, automated attacks, AI
assistance and data analysis in one terminal.

**Your AI in the loop:** point it at a URL once — Pentool starts the proxy, generates and
imports a trusted CA certificate into a headless browser, sends the first request and fills
the project. You start auditing immediately, without manual setup.

> 🧪 **Public beta:** the core is stable, newer modules may still change —
> [what works and what does not](https://pentool.pro/beta.html).

---

## Terminal

**Use Kitty, Alacritty or WezTerm.** They are the terminals Pentool is built, tuned and
measured on — on every platform, including Windows through WSL.

- ✅ **Kitty · Alacritty · WezTerm** — reference terminals (tested on WSLg: true colour,
  mouse, wide glyphs, Kitty keyboard protocol, fast frames).
- 🟡 **Ghostty · iTerm2** — supported, secondary. Ghostty passed our scenario but on WSLg
  ignores the requested window size (caps at 108×40); iTerm2 is macOS-only and not tested.
- ❌ **Windows Terminal · GNOME Terminal · xterm · konsole** — not recommended: older
  rendering, the TUI may draw incorrectly and needs manual tuning.

→ [Terminal support: why these three, the recommended configs and the WSL launch command](docs/i18n/en/TERMINALS.md)

> **Icons show up as squares or blanks?** The terminal font has no emoji coverage.
> On Debian/Ubuntu/WSL one command fixes it: `sudo apt install -y fonts-noto-color-emoji`
> (then restart the terminal, and `fc-cache -fv` if it still looks wrong). Without a
> suitable font you can switch **Settings → Interface → Panel icons** to `ascii` —
> the interface stays fully readable.

---

## Overview

![Pentool demo](https://raw.githubusercontent.com/DrXOps/pentool/main/screens/pentool_demo.gif)

---

## Features

- **🌐 Proxy** — intercept and modify HTTP/HTTPS traffic in real time; scope, Match &
  Replace rules, WebSocket capture, load-more history with a `Showing N of M` counter.
- **🔄 Repeater** — replay requests with any edits; tabs survive restarts. In-panel search
  (`Ctrl+F` in the request or response block), a request/response diff (`Ctrl+D`) and an
  undo step-back button with the step count.
- **💥 Intruder** — Sniper, Battering Ram, Pitchfork and Cluster Bomb; an optional payload
  prefix that is highlighted in the response, and a Smart Payload Generator (PRO).
  Adaptive limits (PRO) tune threads and delay with AIMD: slower on 429/`Retry-After`,
  faster when the target recovers, never above the licensed thread budget.
- **🔍 Scanner** — active and passive analysis: SQLi, XSS, SSTI, LFI, RCE, SSRF, XXE, CORS,
  JWT flaws and more; context-aware payloads, WAF bypass, time-based and boolean-blind
  techniques.
- **🕷 Spider** — crawl pages, forms, API endpoints and JS files, with optional JavaScript
  rendering via Lightpanda (binary installed on consent; Linux/WSL only, plain HTTP fallback
  elsewhere).
- **🎯 Target / Site Map** — build a site map from proxy traffic, manage scope, filter hosts.
- **🤝 OAST Collaborator (PRO)** — capture URL, Sent/Received counters and the Collab tab
  (hotkey `L`); interactions received at the end of a scan become `oast` findings. Honest limit:
  path-based capture URLs catch HTTP callbacks, not DNS-only lookups.
- **🧭 Recon (PRO)** — subdomains via certificate transparency and AI, CDN detection, real
  IP discovery; findings land in Target with a `source=recon` marker.
- **🔐 Decoder · Comparer · Sequencer** (Utils) — 19 encode/decode/hash operations with
  chaining, side-by-side diff, token entropy analysis with FIPS tests.
- **🧩 Plugins** — extend the tool without touching the core; PRO plugins add scanners,
  smart payloads and report generators.
- **⚡ Async core** — the proxy, the scanner and the UI share one `asyncio` engine: a long
  scan does not freeze the interface and the proxy keeps capturing while it runs.
- **📦 One-line install** — `uv tool install pentool` on Linux, macOS and Windows (WSL).
- **🆓 Open source + PRO extensions** — the base is free and open; PRO unlocks advanced
  features and funds development.

---

## Agent MCP, core and the ecosystem

- **🤖 Agent MCP — [`pentool-mcp`](https://github.com/DrXOps/pentool-mcp)** — the official MCP
  server (47 tools over stdio: read findings and proxy history, run scoped scans, Repeater,
  Intruder, Spider), 4 agent skills, harness adapters for Claude Code, Cursor, Codex and DSH,
  and a one-command installer:
  `uv tool install pentool-mcp && pentool-mcp install --harness claude-code`. Read-only by
  default, project scope guard, JSONL audit log. `pentool-mcp` on PyPI ·
  `ghcr.io/drxops/pentool-mcp` (Docker, stdio via `docker run -i`). `pentool mcp serve` in this
  package is only a migration stub since 0.7.0 — the agent server lives in `pentool-mcp`.
- **🧱 [`pentool-core`](https://github.com/DrXOps/pentool-core)** — shared core library (config,
  storage, API, services, modules, proxy) without TUI dependencies; installed automatically as a
  dependency of `pentool` and `pentool-mcp`.
- **🧠 [`pentool-ml`](https://github.com/DrXOps/pentool-ml)** — optional local AI/ML backend
  (HTTP on 127.0.0.1) behind the AI gateway. Code is public; pre-trained model weights and
  datasets are distributed privately. Without model files AI degrades gracefully.
- **📦 Docker** — `docker build -t pentool .` for the TUI/CLI, or the optional MCP image
  `ghcr.io/drxops/pentool-mcp` (`docker run -i --rm`, no `-t`); the TUI itself needs no Docker.

```
pentool (TUI + CLI) ──┬─> pentool-core (shared core) <─ pentool-pro (private wheels)
pentool-mcp (MCP) ────┘
pentool-ml (optional local model sidecar) <─ pentool-core AI gateway
```

---

## Quick start

```bash
# Install (isolated, one command)
uv tool install pentool

# Launch the TUI for a target: the proxy starts, the target is seeded and opened in the
# built-in browser through the proxy, so real traffic lands in HTTP History + Target
pentool --url https://example.com

# Same without the browser: one plain HTTP request, no JavaScript
pentool --url https://example.com --no-browser

# Headless scan — CI/CD (GitHub Actions, GitLab CI, Jenkins)
pentool --url https://example.com --headless --output result.json

# Open the most recent project
pentool --last

# PRO: activate a key, start the trial, show what is active
pentool license activate PTOOL-XXXX-XXXX-XXXX
pentool license trial
pentool license status

# Which version is the `pentool` command actually running?
pentool --version
```

Upgrade later with `uv tool install --force pentool@latest` (or run `uvx pentool@latest` for
a one-off without touching the installed command).

---

## CI/CD — headless security scanning

Pentool runs fully headless for CI/CD pipelines. Full guide: [CI/CD Guide](docs/CI_CD.md).

```bash
# Minimal
pentool --url https://example.com --headless --output result.json

# Full pipeline
pentool --url https://example.com --headless \
    --check xss,sqli,info_leak \
    --threads 20 --delay 0.2 \
    --ai \
    --crawl --depth 3 --max-pages 100 \
    --format html --output report.html
```

### CLI flags

| Flag | Default | Description |
|------|---------|-------------|
| `--url URL` | required | Target URL (repeatable) |
| `--headless` | — | Run without the TUI |
| `--output PATH` | — | Save the report (`.json` / `.html` / `.csv`) |
| `--check NAMES` | all | Comma-separated checks |
| `--threads N` | 10 | Parallel threads |
| `--delay SEC` | 0.0 | Delay between requests |
| `--max-rps N` | 0 (unlimited) | Hard cap on requests per second for the whole scan |
| `--ai` | — | AI-assisted scanning (endpoint discovery, WAF bypass, payload generation) |
| `--crawl` | — | Crawl the target before scanning |
| `--depth N` | 3 | Crawl depth |
| `--max-pages N` | 100 | Max pages to crawl |
| `--format FMT` | auto | Report format: `json`, `html`, `csv` |
| `--no-browser` | — | With `--url`: one plain HTTP request instead of the browser |
| `--install-browser` | — | Download the Lightpanda browser without asking |
| `--last` | — | Open the most recent project on TUI start |

Ready-to-copy GitHub Actions / GitLab CI templates are in the
**[CI/CD Guide](docs/i18n/en/CI_CD.md)**.

---

## Documentation

- [🚀 First Run: certificate and first intercept](docs/i18n/en/FIRST_RUN.md) — start here
- [Quick Start Guide](docs/i18n/en/QUICKSTART.md)
- [User Guide](docs/i18n/en/USER_GUIDE.md)
- [CI/CD Guide (headless)](docs/i18n/en/CI_CD.md)
- [Installation](docs/i18n/en/INSTALLATION.md)
- [Plugin Development](docs/i18n/en/PLUGIN_DEVELOPMENT.md)
- [Plugin API Reference](docs/API_CONTRACTS.md)

Full docs: **[pentool.pro](https://pentool.pro)**

---

## Beta / testing mode

> **Pentool is in public beta.** All free modules are fully functional. PRO features are
> being built — press **Start 14-day trial** in *Settings → License* to evaluate them
> (one trial per machine).

### For bloggers and content creators

Running a security blog, YouTube channel or Telegram channel? Write an honest review and
recommend Pentool to your audience — we will give you a **permanent PRO license** for free.
No minimum follower count; quality matters more than reach.
→ **[@sudores](https://t.me/sudores)** on Telegram.

---

## Support the project

Pentool is built and maintained by a solo developer in spare time. If it saves you hours on
a pentest, consider giving back — every contribution funds new features, fixes and faster
releases.

- ⭐ **[Star on GitHub](https://github.com/DrXOps/pentool)** — free, takes two seconds
- 💸 **[Sponsor the project](https://pentool.pro)** — $5 (individual) or $50 (company, includes logo placement)
- 🔑 **[PRO license — $29 beta price](https://pentool.pro)** — early access and a lifetime loyalty discount
- 💬 **Share** — tell a colleague, post a review, mention Pentool in a writeup

> Building tools is lonely work. A star or a kind word genuinely matters. Thank you. 🙏

---

## Contributing

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a
pull request.

---

## Acknowledgments

- **[codeby.net](https://codeby.net/)** — community support and feedback

---

## License

Distributed under the **AGPL-3.0** license; see [LICENSE](LICENSE). PRO extensions are
available under a commercial license.

---

## Contact

- **Website:** [pentool.pro](https://pentool.pro)
- **Telegram channel:** [t.me/pentool_pro](https://t.me/pentool_pro)
- **Telegram:** [@sudores](https://t.me/sudores)
- **Email:** support@pentool.pro
- **Author:** Anatoly Kashtanov (DoctorX)

---

⭐ If Pentool saves you time, a GitHub star helps the project grow — thanks!
