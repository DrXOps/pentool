"""Main CLI command group."""

from __future__ import annotations

import click

from pentool.core.config import get_config
from pentool.core.logging import setup_logging


@click.group(invoke_without_command=True)
@click.version_option(package_name="pentool")
@click.option("--config", "config_path", default=None, help="Path to the configuration file.")
@click.option("--verbose", "-v", is_flag=True, default=False, help="Verbose output (DEBUG).")
@click.option(
    "--url",
    "cli_urls",
    multiple=True,
    default=None,
    help="Target URL(s). Without --headless: opens the target in the built-in browser and captures the traffic; use --no-browser for one plain HTTP request.",
)
@click.option("--headless", is_flag=True, default=False, help="Run without the TUI (headless), for CI/CD automation.")
@click.option("--output", "cli_output", default=None, help="Save headless findings to file (.json / .html / .csv).")
@click.option(
    "--check", "cli_checks", default=None, help="Comma-separated checks (e.g. xss,sqli,info_leak). Default: all."
)
@click.option(
    "--threads", "cli_threads", default=10, type=int, show_default=True, help="Number of parallel scan threads."
)
@click.option(
    "--delay", "cli_delay", default=0.0, type=float, show_default=True, help="Delay between requests (seconds)."
)
@click.option(
    "--max-rps",
    "cli_max_rps",
    default=0.0,
    type=float,
    show_default=True,
    help="Maximum requests per second for the whole scan (0 = unlimited).",
)
@click.option(
    "--no-browser",
    "cli_no_browser",
    is_flag=True,
    default=False,
    help="With --url: do not open the built-in browser; make one plain HTTP request through the proxy.",
)
@click.option(
    "--install-browser",
    "cli_install_browser",
    is_flag=True,
    default=False,
    help="Download the Lightpanda JS browser (~150 MiB, one time) without asking.",
)
@click.option(
    "--ai",
    "cli_ai",
    is_flag=True,
    default=False,
    help="Enable AI-assisted scanning (endpoint discovery, WAF bypass, payload gen).",
)
@click.option("--last", "cli_last", is_flag=True, default=False, help="Auto-open the most recent project on TUI start.")
@click.option(
    "--crawl",
    "cli_crawl",
    is_flag=True,
    default=False,
    help="Crawl the target before scanning (requires Lightpanda for JS).",
)
@click.option("--depth", "cli_depth", default=3, type=int, show_default=True, help="Crawl depth (requires --crawl).")
@click.option(
    "--max-pages",
    "cli_max_pages",
    default=100,
    type=int,
    show_default=True,
    help="Max pages to crawl (requires --crawl).",
)
@click.option(
    "--format",
    "cli_format",
    default="auto",
    type=click.Choice(["auto", "json", "html", "csv"], case_sensitive=False),
    help="Report format (default: auto from --output extension).",
)
@click.pass_context
def cli(
    ctx: click.Context,
    config_path: str | None,
    verbose: bool,
    cli_urls: tuple[str, ...] | None,
    headless: bool,
    cli_no_browser: bool,
    cli_install_browser: bool,
    cli_ai: bool,
    cli_last: bool,
    cli_output: str | None,
    cli_checks: str | None,
    cli_threads: int,
    cli_delay: float,
    cli_max_rps: float,
    cli_crawl: bool,
    cli_depth: int,
    cli_max_pages: int,
    cli_format: str,
) -> None:
    """Pentool — web app security toolkit (TUI, CLI/CI/CD with --url --headless --check)."""
    ctx.ensure_object(dict)

    cfg = get_config()
    if config_path:
        from pentool.core.config import Config, set_config

        cfg = Config.load(config_path)
        # Also install it as the process-wide config: `PentoolApp()` (and every
        # screen, service and dialog behind it) reads `get_config()`, so without
        # this the file given by `--config` only affected the log setup — a run
        # with `proxy_port: 8099` still started on the default 8080 and killed
        # the daemon of an already running instance (T-024).
        set_config(cfg)

    log_level = "DEBUG" if verbose else cfg.log_level
    setup_logging(cfg.log_file, log_level)

    ctx.obj["config"] = cfg

    # click.group without invoke_without_command — cli() runs only when there is
    # no subcommand. That is why the --url --headless mode is handled here.
    if cli_urls:
        urls = list(cli_urls)
        if headless:
            if cli_crawl:
                from pentool.utils.lightpanda import is_lightpanda_available

                if not is_lightpanda_available():
                    click.echo(
                        "--crawl needs the built-in browser (Lightpanda), which is not installed. "
                        "Install it with: pentool --install-browser (or drop --crawl).",
                        err=True,
                    )
                    raise SystemExit(2)
            from pentool.cli.headless import run_headless_scan

            names = [c.strip() for c in cli_checks.split(",")] if cli_checks else None
            exit_code = run_headless_scan(
                urls,
                output=cli_output,
                check_names=names,
                concurrency=cli_threads,
                delay=cli_delay,
                max_rps=cli_max_rps,
                use_ai=cli_ai,
                crawl=cli_crawl,
                crawl_depth=cli_depth,
                max_pages=cli_max_pages,
                report_format=cli_format,
            )
            # The exit code IS the CI verdict: a refused licence gate or a failed
            # scan must turn the pipeline red instead of exiting 0.
            if isinstance(exit_code, int) and exit_code != 0:
                raise SystemExit(exit_code)
        else:
            from pentool.tui.app import PentoolApp

            # --url means "open this target in the built-in browser": the JS browser is
            # downloaded ONLY with consent (one-off ~150 MiB), and if the user declines or
            # it cannot be installed, the run says so and falls back to a plain HTTP request
            # instead of silently doing nothing.
            browser = not cli_no_browser
            if browser:
                from pentool.utils.lightpanda import (
                    ensure_lightpanda_with_consent,
                    is_lightpanda_available,
                )

                ensure_lightpanda_with_consent(auto_yes=cli_install_browser)
                if not is_lightpanda_available():
                    click.echo(
                        "Browser engine (Lightpanda) is not installed: the target will be opened "
                        "with a plain HTTP request, no JS. Install it with: pentool --install-browser",
                        err=True,
                    )
                    browser = False

            app = PentoolApp()
            app._pending_start_urls = urls
            app._pending_start_browser = browser
            app._pending_start_ai = cli_ai
            app.run()
    elif (cli_last or config_path) and not ctx.invoked_subcommand:
        # `--last` and `--config FILE` both mean "start the TUI"; `--config` used to
        # fall through to the help branch below, so the flag printed --help and exited 0
        # without ever launching the app (E2E RUN-2026-12-18 B-1). The file itself is
        # already installed as the process config above, so the app picks it up.
        # A sub-command (`pentool --config FILE license …`) is not a TUI launch and
        # falls through to the branch below.
        from pentool.tui.app import PentoolApp

        app = PentoolApp()
        if cli_last:
            app._pending_open_last = True
        app.run()
    elif ctx.invoked_subcommand:
        # The group is `invoke_without_command=True`, so this callback also runs when a
        # sub-command was given. Printing help here swallowed `pentool license …`
        # completely — the sub-command never got control. Just let it run.
        return
    else:
        click.echo(ctx.get_help())
        ctx.exit(0)


# ── Sub-commands ──────────────────────────────────────────────────────────────
# `license` is the only group wired so far, and it is the one the interface, the site
# and the docs kept pointing at while it did not exist (`pentool license trial` used to
# answer "No such command"). The other modules in this package (`scan.py`, `proxy.py`,
# `ai_cmd.py`, `project.py`) are still unreachable and are tracked for removal in
# develop/DONE.md — mounting a command that half-works is worse than none.
from pentool.cli.license_cmd import license as license_group  # noqa: E402

cli.add_command(license_group)


@click.group("mcp")
def mcp_group() -> None:
    """Agent MCP server (stdio JSON-RPC) — external agents → Pentool."""


@mcp_group.command("serve")
@click.option("--project", "project_path", default=None, type=click.Path(), help="Project database path.")
@click.option("--db", "db_path", default=None, type=click.Path(), help="Alias for --project.")
@click.option("--read-only/--no-read-only", default=True, help="Block write tools (all current tools are read-only).")
@click.option(
    "--allow-active",
    is_flag=True,
    default=False,
    help="Enable active tools (network requests, writes). Still subject to scope guard, limits and PRO gate.",
)
@click.option(
    "--unsafe-any-host",
    is_flag=True,
    default=False,
    help="Skip the scope host check for active tools (logged and stamped into every audit line).",
)
@click.option(
    "--tool",
    "tools",
    multiple=True,
    help="Restrict the server to these tools (repeatable, comma-separated).",
)
@click.option(
    "--export-dir",
    "export_dir",
    default=None,
    type=click.Path(),
    help="Directory that file-writing tools may write into.",
)
@click.pass_context
def mcp_serve(
    ctx: click.Context,
    project_path: str | None,
    db_path: str | None,
    read_only: bool,
    allow_active: bool,
    unsafe_any_host: bool,
    tools: tuple[str, ...],
    export_dir: str | None,
) -> None:
    """Run the Pentool Agent MCP server over stdio."""
    from click.core import ParameterSource

    from pentool.mcp.server import serve
    from pentool.mcp.tools import TOOLS

    # `--read-only` wins over `--allow-active` when the user asked for both, so an
    # explicit "block writes" is never silently turned into "allow writes".
    explicit_read_only = ctx.get_parameter_source("read_only") == ParameterSource.COMMANDLINE and read_only
    if allow_active and explicit_read_only:
        click.echo("mcp: --read-only and --allow-active both given; staying read-only", err=True)
        allow_active = False
    effective_read_only = read_only and not allow_active

    all_names = [t["name"] for t in TOOLS]
    allowlist: list[str] | None = None
    if tools:
        allowlist = []
        for chunk in tools:
            for name in chunk.split(","):
                name = name.strip()
                if name and name not in allowlist:
                    allowlist.append(name)
        unknown = [name for name in allowlist if name not in all_names]
        if unknown:
            click.echo(
                f"mcp: unknown tool(s): {', '.join(unknown)} (use --tool with a name from tools/list)",
                err=True,
            )
            raise SystemExit(2)

    mode = "read-only" if effective_read_only else "active"
    scope = "unsafe-any-host" if unsafe_any_host else "guarded"
    tools_summary = (
        f"{len(allowlist)}/{len(all_names)} ({','.join(allowlist)})" if allowlist is not None else str(len(all_names))
    )
    click.echo(f"mcp: mode={mode} tools={tools_summary} scope={scope}", err=True)

    serve(
        db_path=db_path or project_path,
        read_only=effective_read_only,
        allow_active=allow_active,
        unsafe_any_host=unsafe_any_host,
        allowlist=allowlist,
        export_dir=export_dir,
    )


cli.add_command(mcp_group)
