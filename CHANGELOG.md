# Changelog

All notable changes to Pentool are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

Earlier releases are available on the
[GitHub releases page](https://github.com/DrXOps/pentool/releases).

## [0.7.2] - 2026-12-25

### Fixed — `pentool update` command restored

- `pentool update` failed with `Error: No such command 'update'` even though the startup
  popup and Settings told users to run it. The CLI now mounts the `update` command again
  (`pentool update` and `pentool update --check`).
- `pentool update` checks GitHub releases, detects the install method (`uv tool`, `pipx`,
  `pip`, or a uv venv without pip via `uv pip install --python`), runs the matching upgrade
  command, and reports clear errors with manual upgrade hints on network/permission/unknown
  install failures — no traceback.
- `pentool update --check` prints the installed and latest versions without installing.
- `pentool-core` version aligned to 0.7.2 (shared 0.7.x train; no core functional changes).

## [0.7.1] - 2026-12-25

### Removed — local model assistant cut

- The built-in LLM assistant was removed completely: `pentool ai` CLI group and `--ai` flag,
  first-run model download prompt, `pentool/services/ai/**` gateway/provider/factory/prompts,
  `pentool-ml` extra and sidecar integration, AI fields/controls in Settings, Dashboard,
  Target and Scanner (Use AI, Select AI, AI bypass), PRO `AIWorker` + payload/WAF/verify
  queues, LLM calls in Recon, `LLMAnalyzer` stub and the local model download.
- Deterministic equivalents stay in the scanner/ML layer: heuristic confidence scoring
  (`HeuristicScorer`, shown as heuristic confidence), deterministic Recon (crt.sh + DNS/
  endpoint/param wordlists + status/size/form endpoint ranking), PRO Intruder Smart Payloads
  (`payloads_pro.generate_smart_payloads`, independent of any AI toggle) and the scanner ML
  layer (early-stop cap 12, payload ordering, triage rules, dedup, scan stats).
- Docs/site/marketing/READMEs/package metadata cleaned of assistant/model/sidecar claims;
  Agent MCP positioning (`pentool-mcp`) and deterministic scanner intelligence wording kept.

Scanner recall/quality train, deterministic scanner ML layer (release defaults enabled),
removal of the local model assistant and the presentation pass.

### Scanner (PRO)

- **Auth/session & crawl**: verified session cookie for probes and real Set-Cookie
  propagation; logout/static form actions and login endpoints skipped; POST form
  extraction keeps real form actions and the final redirected URL; distinct path targets
  kept (e.g. VAmPI `/users/v1/<name>` path point), reused SiteMap/cache POST forms
  preserved.
- **Recall fixes**: SQLi error/boolean/time-based neutral-control baselines plus
  login-bypass / JSON login detection; XSS context sweep with payload cap and
  PHP warning/include-error echo rejection; SSRF indicator payload/scheme-URL echo strip,
  seed-internal control and local-fetch differential; RCE output-echo strip and
  time-based confirmation (benign same-length control, two fresh fast baselines, two
  consistent slow repeats, PHP-error page rejection); broken_auth stripped-auth/bypass/
  verb probes opt out of shared extra headers (`skip_extra_headers`), login-redirect
  treated as protected, same-page identity/state-delta guard; generic path points skip
  page/script extensions so traversal payloads no longer leak into URL paths.
- **Budget & performance**: request budget defaults 200k total / 100k per-target /
  30k per-check with per-URL-prefix target buckets; `ScanConfig` overrides unchanged
  (`0` = unlimited).
- **Scanner ML layer** (wired via `ScanConfig`: `early_stop_cap`, `payload_order`,
  `ml_triage_mode`, `scan_stats_path`, `dedup_tasks`; release defaults ON as listed below):
  - per-task scan stats (`attempts_sent`, `hit_index`, `stop_reason`, `check`,
    `primary_type`, `finding_count`, `elapsed_ms`; JSON at `scan_stats_path` and
    `get_scan_stats()` on engine/orchestrator/ScannerAPI);
  - AttemptGate early-stop with a login-bypass exemption floor (70 attempts) for SQLi
    login/credential tasks so the structured login-bypass phase is not cut off;
  - PayloadOrderer prior-family ordering (xss alert, lfi `/etc/passwd`, rce `id`,
    sqli tautology/union/quote first; deterministic, no payload removed);
  - FindingTriage proof-filter rules (`off` / `advisory` / `enforce`): drops residual
    noise classes (`ssrf_indicator_echo`, `broken_auth_auth_page`, `xss_php_error_echo`,
    `host_header_info`) only with weak evidence; advisory adds `ml_triage` marker + tag
    without dropping; time-based findings are never rule-dropped.
- **Phase 2 quick wins**:
  - path-point static-extension gate (default ON): generic path-point mutations are
    skipped for static file extensions (`.md`, `.bak`, `.old`, `.pyc`, `.gg`, images,
    fonts, archives, `.pdf`, `.map`, `.json`, plus page/script extensions); extensionless
    API path parameters (VAmPI `/users/v1/<name>`, Juice `/api/...`) keep their point
    (after7: 16 632 requests / 10.6 % saved, 0 findings lost);
  - template dedup (`dedup_tasks`, release default ON): one task per identical
    `(scheme, host:port, method, path, point_kind, point_name, check)` shape keeps the
    lexicographically first URL representative (different hosts are never collapsed);
    `scan_stats` exposes `duplicate_groups`, `dedup_saved`
    (actual tasks removed; 0 when dedup is off), `dedup_potential_saved` (dry-run
    estimate) and `dedup_applied` (after7: 157 147 → 114 006 attempts, −27.5 %, all
    findings kept; after8 with defaults: 12 347 requests, −92.1 %);
  - login-bypass exemption verified live on Juice JSON login with `early_stop_cap=12`
    + `payload_order=prior`: `email` SQLi found at attempt 5 (hit_index 5), `password`
    task capped at 70 (`early_stop`), after8 TP 35/35 at 12 347 requests / 308.9 s
    with K=8 (K=12: 26 939 requests / 501.6 s, TP 35/35);
  - broken_auth probe resilience: failed probes (`Server disconnected` under load) are
    retried once; a failed baseline probe aborts the task as inconclusive and failed
    stripped/bypass/verb probes are skipped, removing the after8 HTTP-verb-override
    false positive on DVWA `xss_s` (real 401→200 verb-override bypasses still report).
- **Release defaults (after8 validated)**: `early_stop_cap=12` (K=8 validated on labs
  with max sweep hit index 6; 12 kept as safety margin), `payload_order=prior`,
  `ml_triage_mode=enforce`, `dedup_tasks=true`, `scan_stats_path=""`; every knob remains
  configurable via `ScanConfig` / `configure_engine` (0 / `"off"` / `False` switch off).
  after8 combined profile: TP 35/35 reachable, FN 0, FP 0, 12 347 requests (−92.1 %),
  308.9 s (−77.0 %), 0 noise findings.

### Presentation and machine-discoverability pass (no product code changes)

- **README**: new "Agent MCP, core and the ecosystem" section (links to `pentool-mcp`,
  `pentool-core`, Docker image, one-command install, ecosystem diagram); honest
  Lightpanda wording for Spider; OAST Collaborator (PRO) feature bullet.
- **Docs site** (`pentool.pro`): new `#mcp` section (47 tools, 4 skills, 4 harnesses, install
  commands), "Eleven tabs, eleven jobs" + Collab card, deterministic Recon wording,
  optional MCP Docker note next to the no-Docker TUI line;
  `robots.txt`, `sitemap.xml` (en/ru/zh/hi with hreflang), 1200×630 OG image, `og:image`
  dimensions, `twitter:image` and JSON-LD `SoftwareApplication`.
- **Installation / CI docs** (en/ru): all 4 harnesses (`claude-code`, `cursor`, `codex`, `dsh`),
  4 skills, GHCR tag `1.0.3` (`:1`, `:latest`), native/WSL2/Docker delivery modes.
- **Package metadata** (`pyproject.toml`): description names the MCP server for agents,
  keywords include `mcp`, `ai-agents`, `model-context-protocol`, `terminal`, `tui`,
  Homepage/Documentation point at `pentool.pro`, `Development Status :: 4 - Beta`.
- **LICENSE**: canonical full GNU AGPL-3.0 text (GitHub license detection now reports AGPL-3.0).
- **Version matrix**: expects `pentool-mcp` 1.0.3 (independent 1.0.x line).

## [0.7.0] - 2026-12-24

The split release: the Agent MCP server moves out into its own package and repository
(`pentool-mcp`), the core, API and service modules move to `pentool-core`, and the in-product MCP
sidecar is replaced by the local model gateway (`pentool-ml`). Alongside the split: the OAST
collaborator is complete, the pipeline stops losing data, the Scanner verifies its hits, and
Playwright is gone.

### Added

- **OAST collaborator end to end** — with the Settings → Network checkbox on, the Scanner picks
  up the capture URL automatically and sends OOB payloads; Sent / Received counters are stored per
  project (`oast_counters`) and survive a restart; interactions received at the end of an active
  scan become Scanner findings (`oast`; HIGH for `rce` payloads, MEDIUM otherwise) without
  duplicates; the collaborator token is cached per process.
- **Pipeline P0** — Stop saves the findings collected so far; the SiteMap stores query variants
  and POST forms (with a migration for existing project databases); the Scanner enforces the
  project scope fail-closed (an empty scope denies active tools, an explicit target host is
  auto-added to the scope); the OOB poll no longer blocks the event loop.
- **Scanner quality** — typed JSON mutations, multipart text-field mutations, a GraphQL SQLi
  probe (named honestly), SQLi confirmation via error / boolean / time with TRUE/FALSE probes,
  RCE confirmation by repeating the echo, a DOM XSS flow check, OAuth probes only on real OAuth
  parameters, `sensitive_data` key context, `broken_auth` compared with the original response,
  and header injection points only for headers that are actually present.
- **`pentool-core` 0.7.0** — core, API and service modules without the TUI, in its own
  repository `DrXOps/pentool-core`; `pentool` 0.7.0 depends on `pentool-core>=0.7,<0.8`.
- **`pentool-mcp` 1.0.0** — the Agent MCP server (same 47-tool surface) moved out of `pentool`
  into `DrXOps/pentool-mcp` (package `pentool_mcp`): `skills/pentool-scan`,
  `harnesses/claude-code`, one-command install scripts (`scripts/install.sh` / `install.ps1`),
  CLI `serve` / `install` / `update` / `browser` / `skills` / `doctor` / `pro`, `.mcp.json`,
  Docker image with a GHCR publish workflow, and a WSL2 install mode.
- **`pentool-ml`** — the local model sidecar, renamed from `pentool-mcp-server`; `pentool[ai]`
  now installs `pentool-ml`, and the gateway talks to it over HTTP v1 (`/v1/health`,
  `/v1/generate`) through `LocalModelBackend`. Model weights and datasets are private
  artifacts, not part of the public package or repository.
- **Quality gates** — coverage floors and guards from the previous wave, and a blocking security
  job in CI.

### Changed

- **UI and CLI without MCP** — AI labels in the dashboard and CLI, `ai_*` config keys (the old
  `ai_mcp_*` keys are still read as legacy aliases for one release).
- **Scope policy** — the scan scope check is fail-closed (Option A): the project scope is the
  only authority; an explicit target is added to the scope automatically.
- **Browser** — Lightpanda is the only JS-rendering engine (Linux/WSL only; bundled in the
  `pentool-mcp` Docker image); `--real` capture stays unavailable on Windows/macOS.

### Removed

- **`pentool mcp serve`** — now a migration stub that prints the move to `pentool-mcp` and exits
  with code 2.
- **Legacy `pentool-mcp-server` stdio fallback** — removed; the ML layer is installed explicitly
  (`pentool ai setup`).
- **Rejected collaborator rooms** — the rooms client, its tests, the `team_collab` feature
  constant and the worker's room routes are removed.
- **Playwright / Chromium** — removed from the product code and dependencies.
- **Docs-only MCP server design** (`mcp-docs-server`) — dropped; docs tools (`docs_list`,
  `docs_search`, `docs_read`) live in `pentool-mcp`.

### Migration notes

- Install the MCP server separately: `pip install pentool-mcp` and `pentool-mcp install` (or the
  one-command scripts from `DrXOps/pentool-mcp`). `pentool mcp serve` only prints the stub
  message and exits 2.
- `pentool` 0.7.0 requires `pentool-core>=0.7,<0.8`; pip pulls it in together with `pentool`.
- Scope is the authority: give the project a scope — an empty scope denies active scanning;
  explicit targets are auto-added to it.
- `pentool[ai]` now pulls `pentool-ml` instead of `pentool-mcp-server`; old `ai_mcp_*` config
  keys are read as aliases for one release.

## [0.6.3] - 2026-12-20

A release for out-of-band testing and for the edges that used to break a session: an
OAST collaborator, window transparency with translucent in-app surfaces, and a pass
over license gating, the headless CLI and the tabs that used to crash the app.

### Added

- **OAST collaborator** — a Burp-style collaborator for out-of-band testing: a Settings
  checkbox to enable it, a capture URL, and a `Collab` tab with Sent / Received counters
  and a table of the interactions that arrived.
- **Window transparency** — the terminal opacity is a setting (`terminal_opacity`), also
  toggled with `F3`.
- **Translucent in-app surfaces** — a separate opacity setting (`ui_opacity`) for the
  surfaces drawn inside the window.

### Changed

- **Scanner OOB payloads** — out-of-band payloads are now path-based.
- **Headless CLI exit code** — the headless CLI now sets an exit code.
- **License gating for the CLI and MCP** — Scanner through the CLI and MCP is gated on the
  `scanner_pro` license.

### Fixed

- **License checks fail closed** — an expired key is rejected instead of being accepted.
- **Scanner → Target: the initial host** (BUG-41) — the target host now reaches Target
  when the scan starts.
- **Stale tab activation** — activating a tab that was gone crashed the app; Send to
  Scanner no longer kills the session.
- **Intruder error message** — an error is no longer reported as an empty message.
- **Proxy history sort** — sorting the proxy history keeps its rows.
- **Project dialog** — Enter confirms the typed name.
- **Headless CLI results** — a headless run no longer reports duplicate findings.
- **Site copy** — wording in the site copy corrected.

## [0.6.2] - 2026-12-16

A large release: a project-wide custom request header and per-host request limit, a
Recon module that actually discovers, one progress gauge for the whole TUI, and a
clipboard paste that no longer freezes the interface.

### Added

- **Per-host request limit** (Settings → Network) — one project-wide cap on requests per
  second per host, enforced by Scanner, Intruder, Recon, Spider and auto-scope.
- **Scanner rate cap** — `Max req/s` per scan and `--max-rps` in the CLI.
- **Custom request header** — a project setting applied to every request Pentool sends
  to a target (Scanner, Intruder, Repeater, Proxy, Spider, Recon, `--url`, Lightpanda).
- **Recon: real reconnaissance** — tech-aware wordlists, robots.txt / sitemap.xml / HTML
  links / JS literals, soft-404 baseline, an exact request counter; Pause, Resume and
  Stop go through the run control, and results are painted while the run works.
- **Recon → Target in real time** — discovered endpoints go into the project's SiteMap
  and a mounted Target tree is repainted as they arrive.
- **Recon context menus** — right-click (or `m` / Enter) on a subdomain, endpoint or
  param-fuzz hit: Send to Repeater / Intruder / Scanner, Add to Scope, Copy.
- **One progress gauge** — the dashboard's CPU scale in Intruder, Recon and Scanner,
  drawn at half the dashboard's height.
- **PRO tests in CI** — `.github/workflows/pro-tests.yml` in the private repository.

### Changed

- **Clipboard paste** — the clipboard is read on a worker thread, and Tk is tried before
  the Windows interop: pasting no longer freezes the UI for seconds under WSL.
- **Intruder** — Results under Positions in a resizable column, a compact Settings /
  Actions box, the Smart payload button labelled `🧠 Smart`.
- **Settings → Network** — the payload-prefix and paste fields are visible again.

### Fixed

- **Recon → Target: the initial host** — the domain you enter and every live
  subdomain now land in the project's SiteMap at once, even when no endpoint was
  found; `ReconDiscovered` reaches the UI again (the runner called a missing
  `EventBus.publish`).
- **Recon → Repeater no longer opens an empty request** — a row from the
  subdomain, endpoint or param-fuzz table goes through the same capture path as
  `pentool --url`, but inside the current project: the host is added to Target,
  the built-in browser fetches it through the proxy and the captured request
  (method, headers, body) opens in a new Repeater tab.
- **License activation and trial** — the client called a blocked `workers.dev` host; it
  now uses `license.pentool.pro` and names the error type and host when the network fails.
- **Recon froze the TUI** — DNS lookups ran blocking on the event loop; they now run in
  a thread bounded by the configured timeout.
- **TUI first frame** — the first paint after a module switch is settled, and an Intruder
  tab body mounts before the screen is revealed.
- **Smart payload button** — carries the brain icon; its tooltip names the feature.

## [0.6.1] - 2026-12-05

A follow-up release for the modules that are used every day: Recon keeps what it
found, the Repeater hand-off and search work, the Scanner layout follows the owner's
layout, and Settings can finally show the payload-prefix rows.
