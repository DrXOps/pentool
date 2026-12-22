"""Recon candidate extraction: wordlists + harvesting from robots/sitemap/HTML/JS.

These are the sources that replaced the 30 hard-coded paths. They are pure
text functions, so they are cheap and deterministic to test.
"""

from __future__ import annotations

import pytest

pytest.importorskip("pentool.modules.ai_discovery")

from pentool.modules.ai_discovery import wordlists

from pentool.modules import harvest


def test_common_wordlist_is_far_bigger_than_the_old_thirty_paths() -> None:
    paths = wordlists.endpoint_paths("")
    assert len(paths) > 200, f"only {len(paths)} endpoint candidates — recon is a demo again"
    assert all(path.startswith("/") for path in paths)
    assert len(set(paths)) == len(paths), "duplicate paths in the combined list"


def test_wordlist_selection_follows_the_detected_stack() -> None:
    php = set(wordlists.endpoint_paths("php=8.2"))
    wp = set(wordlists.endpoint_paths("wordpress=6.4"))
    java = set(wordlists.endpoint_paths("spring=3.1"))

    assert "/wp-login.php" in wp
    assert "/actuator/health" in java
    assert "/wp-login.php" not in java
    assert "/wp-login.php" not in php or "/wp-admin" in php


def test_wordlist_loader_skips_comments_and_is_cached(tmp_path) -> None:  # noqa: ANN001
    (tmp_path / "paths_common.txt").write_text("# comment\n/admin\n\n/api  # trailing\n", encoding="utf-8")
    first = wordlists.load_lines("paths_common.txt", tmp_path)
    second = wordlists.load_lines("paths_common.txt", tmp_path)
    assert first == ["/admin", "/api"]
    assert second == first


def test_subdomain_prefixes_and_params_are_loaded_from_data() -> None:
    prefixes = wordlists.subdomain_prefixes()
    assert {"www", "api", "mail", "dev"} <= set(prefixes)
    params = wordlists.param_pairs()
    assert ("debug", "1") in params
    assert ("id", "1 OR 1=1") in params


def test_paths_from_robots_skips_wildcards_and_root() -> None:
    text = "User-agent: *\nDisallow: /admin\nDisallow: /tmp/*.bak\nDisallow: /\nAllow: /public\n"
    assert harvest.paths_from_robots(text) == ["/admin", "/public"]


def test_sitemap_urls_and_paths() -> None:
    robots = "User-agent: *\nSitemap: https://example.com/sitemap_index.xml\n"
    assert harvest.sitemap_urls_from_robots(robots) == ["https://example.com/sitemap_index.xml"]

    sitemap = (
        "<?xml version='1.0'?><urlset>"
        "<url><loc>https://example.com/blog/post-1</loc></url>"
        "<url><loc>https://other.example.org/x</loc></url>"
        "<url><loc>/relative/page</loc></url>"
        "</urlset>"
    )
    assert harvest.paths_from_sitemap(sitemap, "example.com") == ["/blog/post-1", "/relative/page"]
    assert harvest.sitemap_entries(sitemap)[0] == "https://example.com/blog/post-1"


def test_extract_page_links_and_scripts_stay_on_host() -> None:
    html = """
    <html><body>
      <a href="/login">x</a>
      <a href="https://example.com/admin">y</a>
      <a href="https://evil.example.net/out">z</a>
      <a href="#anchor">no</a>
      <a href="mailto:a@b.c">mail</a>
      <form action="/api/v1/search"></form>
      <script src="/static/app.js"></script>
      <script src="https://cdn.example.net/lib.js"></script>
    </body></html>
    """
    links = harvest.extract_page_links(html, "https://example.com/", "example.com")
    assert "/login" in links
    assert "/admin" in links
    assert "/api/v1/search" in links
    assert not any("evil" in link for link in links)
    assert harvest.extract_script_urls(html, "https://example.com/", "example.com") == [
        "https://example.com/static/app.js"
    ]


def test_extract_js_paths() -> None:
    js = """
    const API = "/api/v1/users";
    fetch('/internal/debug');
    const comment = "//not-a-path";
    """
    paths = harvest.extract_js_paths(js)
    assert "/api/v1/users" in paths
    assert "/internal/debug" in paths
    assert "/" not in paths
