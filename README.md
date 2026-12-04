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

Pentool is a **terminal-based (TUI) security tool** for penetration testers and security researchers.  
It combines HTTP interception, vulnerability scanning, automated attacks, AI assistance, and data analysis — all inside your terminal.  
Fast, transparent, and built for real-world testing.

**Your AI in the loop:** point it at a URL once and Pentool spins up the proxy, generates + imports
a trusted CA cert into a headless browser, sends the first request, and fills the project — so you
can start auditing immediately. No lag, no heavy setup.

> ⚠️ **Use a modern terminal emulator.** Pentool's TUI relies on mouse support, true color, and modern rendering (built on the [Textual](https://github.com/Textualize/textual) framework). Legacy terminals (e.g. Windows `cmd.exe`) will render incorrectly. Recommended: **Windows Terminal**, **iTerm2** (macOS), **GNOME Terminal / Kitty / Alacritty / WezTerm** (Linux). On Windows, running inside **WSL** gives the best experience.

> 🧪 **Public beta:** the core is stable, newer modules may change — [what works and what does not](https://pentool.pro/beta.html).

---

## 🎬 Overview

![Pentool demo](https://raw.githubusercontent.com/DrXOps/pentool/main/screens/pentool_demo.gif)

---



## ✨ Features

- **🌐 Proxy**  
  Intercept and modify HTTP/HTTPS traffic in real time. Manage scope, apply Match & Replace rules, capture WebSocket messages.

- **🔄 Repeater**  
  Replay requests with any modifications. Save tabs between sessions and switch between scenarios instantly.

- **💥 Intruder**  
  Run automated payload attacks with four strategies: Sniper, Battering Ram, Pitchfork, Cluster Bomb.  
  **Adaptive limits** (PRO) tune threads and delay to the target on their own — AIMD slows down on
  429/`Retry-After`, speeds up again when the server recovers, and never exceeds the licensed
  thread budget (up to 200).

- **🔍 Scanner**  
  Active and passive vulnerability analysis: SQLi, XSS, SSTI, LFI, RCE, SSRF, XXE, CORS, JWT flaws, and more.  
  Smart context-aware payloads, WAF bypass, time-based and boolean-blind techniques.

- **🕷 Spider**  
  Crawl targets automatically — collect pages, forms, API endpoints, and JS files.  
  JavaScript rendering supported (Lightpanda — fast & lightweight, built-in).

- **🎯 Target / Site Map**  
  Build a site map from proxy traffic, manage testing scope, and filter hosts directly from the UI.

- **🔐 Decoder · Comparer · Sequencer**  
  - **Decoder** — 19 encode/decode/hash operations with chaining support  
  - **Comparer** — side-by-side diff with change highlighting  
  - **Sequencer** — entropy analysis of tokens (sessions, CSRF, JWT) with FIPS tests

- **🧩 Plugin System**  
  Extend functionality without touching the core. PRO plugins add advanced scanners, smart payloads, and report generators.

- **⚡ Async Core**  
  The proxy, the scanner and the interface share one `asyncio` engine: a long scan does not
  freeze the UI, and the proxy keeps capturing while it runs.

- **📦 One-line Install**  
  `uv tool install pentool` — no complex setup, works on Linux, macOS, and Windows (WSL).

- **🆓 Open Source + PRO Extensions**  
  The base version is free and open. PRO extensions unlock exclusive features and support the project.

---

## 🚀 Quick Start

```bash
# Install (recommended — isolated, single command)
uv tool install pentool

# Launch the TUI with a new project for the target (proxy starts, target is seeded);
# the target opens in the built-in browser through the proxy, so real traffic
# lands in HTTP History + Target (uses Lightpanda, consent prompt on first run)
pentool --url https://example.com

# Same, but skip the browser: one plain HTTP request, no JavaScript
pentool --url https://example.com --no-browser

# Headless scan — perfect for CI/CD (GitHub Actions, GitLab CI, Jenkins)
pentool --url https://example.com --headless --output result.json

# Open the most recent project
pentool --last

# PRO: activate a key, start the trial, check what is active
pentool license activate PTOOL-XXXX-XXXX-XXXX
pentool license trial
pentool license status

# Check for updates
pentool update --check
```

> **Windows:** the TUI runs inside WSL2 — see [Running on Windows via WSL2](docs/i18n/en/INSTALLATION.md#running-on-windows-via-wsl2) (WSL, UTF-8 locale, fonts, Kitty).

---

## 🤖 CI/CD — Headless Security Scanning

Pentool runs fully headless for CI/CD pipelines. See the full [CI/CD Guide](docs/CI_CD.md).

```bash
# Minimal
pentool --url https://example.com --headless --output result.json

# Full pipeline
pentool --url https://example.com --headless \\
    --check xss,sqli,info_leak \\
    --threads 20 --delay 0.2 \\
    --ai \\
    --crawl --depth 3 --max-pages 100 \\
    --format html --output report.html
```

### CLI Flags for CI/CD

| Flag | Default | Description |
|------|---------|-------------|
| `--url URL` | required | Target URL (repeatable) |
| `--headless` | — | Run without TUI |
| `--output PATH` | — | Save report |
| `--check NAMES` | all | Comma-separated checks |
| `--threads N` | 10 | Parallel threads |
| `--delay SEC` | 0.0 | Request delay |
| `--ai` | — | AI-assisted scanning (local model) |
| `--crawl` | — | Crawl before scan |
| `--depth N` | 3 | Crawl depth |
| `--max-pages N` | 100 | Max pages |
| `--format FMT` | auto | Report format (json/html/csv) |

Full examples and a ready-to-copy GitHub Actions / GitLab CI template —
see the **[CI/CD Guide](docs/i18n/en/CI_CD.md)**.

---

## 📚 Documentation

- [🚀 First Run: Certificate & First Intercept](docs/i18n/en/FIRST_RUN.md) — start here
- [Quick Start Guide](docs/i18n/en/QUICKSTART.md)
- [User Guide](docs/i18n/en/USER_GUIDE.md)
- [CI/CD Guide (headless)](docs/i18n/en/CI_CD.md)
- [Installation](docs/i18n/en/INSTALLATION.md)
- [Plugin Development](docs/i18n/en/PLUGIN_DEVELOPMENT.md)
- [Plugin API Reference](docs/API_CONTRACTS.md)

Full docs: **[pentool.pro](https://pentool.pro)**

---

## 🧪 Beta / Testing Mode

> **Pentool is currently in public beta.**  
> All **free modules are fully functional**. PRO features are actively being built — press
> **Start 14-day trial** in *Settings → License* to evaluate them (one trial per machine).

### 🎙 For Bloggers & Content Creators

Running a **security blog, YouTube channel, or Telegram channel?**  
Write an honest review and recommend Pentool to your audience — we'll give you a **permanent PRO license, completely free.**

No minimum follower count. We value quality over reach.  
→ Reach out: **[@sudores](https://t.me/sudores)** on Telegram

---

## 💰 Support the Project

Pentool is built and maintained by a solo developer in spare time.  
If it saves you hours on a pentest — consider giving back. Every contribution directly funds new features, fixes, and faster releases.

- ⭐ **[Star on GitHub](https://github.com/DrXOps/pentool)** — free, takes 2 seconds, helps visibility enormously
- 💸 **[Sponsor the project](https://pentool.pro)** — $5 (individual) or $50 (company, includes logo placement)
- 🔑 **[PRO license — $29 beta price](https://pentool.pro)** — early access + lifetime loyalty discount
- 💬 **Share** — tell a colleague, post a review, or mention Pentool in your writeups

> Building tools is lonely work. A star or a kind word genuinely matters. Thank you. 🙏

---

## 🤝 Contributing

Contributions are welcome!  
Please read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a PR.

---

## 🙏 Acknowledgments

Special thanks to:

- **[codeby.net](https://codeby.net/)** — For community support and feedback

---

## 📄 License

Distributed under the **AGPL-3.0** license. See [LICENSE](LICENSE) for details.  
PRO extensions are available under a commercial license.

---

## 📬 Contact

- **Website:** [pentool.pro](https://pentool.pro)
- **Telegram channel:** [t.me/pentool_pro](https://t.me/pentool_pro)
- **Telegram:** [@sudores](https://t.me/sudores)
- **Email:** support@pentool.pro
- **Author:** Anatoly Kashtanov (DoctorX)

---

⭐ If Pentool saves you time, a GitHub star helps the project grow — thanks!
