"""Unit tests: services/tech_detector.py — stack detection, caches and probes.

All network boundaries are faked: an in-memory ``aiohttp`` module for
``detect_tech``/probes, a stub PRO ``TechCache`` and stub Lightpanda/SpiderAPI
helpers for the optional JS-render probe. No real sockets or files are touched.
"""

from __future__ import annotations

import sys
import types

import pytest

from pentool.services import tech_detector as td


@pytest.fixture(autouse=True)
def _clean_cache():
    td._clear_cache()
    yield
    td._clear_cache()


class _FakeHeaders:
    def __init__(self, data=None, cookies=None):
        self._data = dict(data or {})
        self._cookies = list(cookies or [])

    def items(self):
        return self._data.items()

    def getall(self, key, default=None):
        if key.lower() == "set-cookie":
            return list(self._cookies)
        return default


class _FakeResponse:
    def __init__(self, status=200, headers=None, body="", cookies=None, json_data=None, text_body=None):
        self.status = status
        self.headers = _FakeHeaders(headers, cookies)
        self._body = body.encode("utf-8") if isinstance(body, str) else body
        self._json = json_data
        self._text = text_body if text_body is not None else (body if isinstance(body, str) else "")

    async def _read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    @property
    def content(self):
        return types.SimpleNamespace(read=self._read)

    async def json(self):
        return self._json

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def _install_fake_aiohttp(monkeypatch, responses, calls=None):
    """Install a fake aiohttp module; response values may also be Exception instances."""
    calls = calls if calls is not None else []

    class _Session:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def get(self, url, **kwargs):
            calls.append(("GET", url))
            resp = responses.get(url, _FakeResponse(404))
            if isinstance(resp, Exception):
                raise resp
            return resp

        def post(self, url, **kwargs):
            calls.append(("POST", url))
            resp = responses.get(url, _FakeResponse(404))
            if isinstance(resp, Exception):
                raise resp
            return resp

    fake = types.ModuleType("aiohttp")
    fake.ClientTimeout = lambda **kwargs: types.SimpleNamespace(**kwargs)
    fake.ClientSession = _Session
    monkeypatch.setitem(sys.modules, "aiohttp", fake)
    return calls


async def _detect(
    monkeypatch, *, headers=None, body="", status=200, cookies=None, extra=None, force=False, js_render=False
):
    url = "http://target.test/"
    responses = {url: _FakeResponse(status=status, headers=headers, body=body, cookies=cookies)}
    responses.update(extra or {})
    calls = _install_fake_aiohttp(monkeypatch, responses)
    result = await td.detect_tech(url, force=force, js_render=js_render)
    return result, calls


class _StubTechCache:
    """In-memory replacement for the PRO persistent TechCache."""

    store: dict[str, dict] = {}
    fail_get = False
    fail_set = False

    def get(self, host):
        if self.fail_get:
            raise RuntimeError("get failed")
        return self.store.get(host)

    def set(self, host, profile):
        if self.fail_set:
            raise RuntimeError("set failed")
        self.store[host] = profile


# ── fingerprint_from_html ─────────────────────────────────────────────────────


async def test_fingerprint_from_html_empty_or_signal_less_returns_none():
    assert await td.fingerprint_from_html("http://x.test/", "") is None
    assert await td.fingerprint_from_html("http://x.test/", "<html><body>hello</body></html>") is None


async def test_fingerprint_from_html_marks_detected_from_fallback():
    body = "<html><head><script src='jquery-3.7.1.min.js'></script><link href='bootstrap.min.css'></head>"
    profile = await td.fingerprint_from_html("http://x.test/", body)
    assert profile is not None
    assert profile["details"]["detected_from"] == "html_fallback"
    assert "jQuery" in profile["frontend_js"]
    assert "Bootstrap" in profile["css_framework"]


async def test_fingerprint_from_html_returns_none_on_internal_error(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(td, "_make_profile", _boom)
    assert await td.fingerprint_from_html("http://x.test/", "wordpress wp-content") is None


# ── cache helpers ─────────────────────────────────────────────────────────────


def test_cache_roundtrip_and_expiry(monkeypatch):
    pytest.importorskip("pentool.modules.scanner.tech_cache", reason="PRO tree not checked out")
    monkeypatch.setattr("pentool.modules.scanner.tech_cache.TechCache", _StubTechCache)
    _StubTechCache.store = {}
    profile = {"language": "PHP"}
    td.cache_tech_profile("example.test", profile)
    assert td.get_cached_tech("http://example.test/page") is profile

    monkeypatch.setattr(td, "_CACHE_TTL", -1.0)
    assert td.get_cached_tech("http://example.test/page") is None
    monkeypatch.setattr(td, "_CACHE_TTL", 14400.0)
    assert td.get_cached_tech("http://example.test/page") is None


def test_cache_evicts_oldest_when_full(monkeypatch):
    pytest.importorskip("pentool.modules.scanner.tech_cache", reason="PRO tree not checked out")
    monkeypatch.setattr("pentool.modules.scanner.tech_cache.TechCache", _StubTechCache)
    _StubTechCache.store = {}
    monkeypatch.setattr(td, "_CACHE_MAX_SIZE", 2)
    td.cache_tech_profile("a.test", {"n": 1})
    td.cache_tech_profile("b.test", {"n": 2})
    td.cache_tech_profile("c.test", {"n": 3})
    assert td.get_cached_tech("http://a.test/") is None
    assert td.get_cached_tech("http://b.test/") == {"n": 2}
    assert td.get_cached_tech("http://c.test/") == {"n": 3}


def test_get_tech_cache_uses_pro_cache(monkeypatch):
    pytest.importorskip("pentool.modules.scanner.tech_cache", reason="PRO tree not checked out")
    _StubTechCache.store = {"example.test": {"language": "Go"}}
    _StubTechCache.fail_get = False
    monkeypatch.setattr("pentool.modules.scanner.tech_cache.TechCache", _StubTechCache)
    assert td.get_tech_cache("example.test") == {"language": "Go"}
    assert td.get_tech_cache("missing.test") is None


def test_get_tech_cache_import_error_returns_none(monkeypatch):
    monkeypatch.setitem(sys.modules, "pentool.modules.scanner.tech_cache", None)
    assert td.get_tech_cache("example.test") is None


def test_get_tech_cache_exception_returns_none(monkeypatch):
    class _Broken(_StubTechCache):
        def get(self, host):
            raise RuntimeError("db locked")

    monkeypatch.setattr("pentool.modules.scanner.tech_cache.TechCache", _Broken)
    assert td.get_tech_cache("example.test") is None


def test_cache_tech_profile_import_error_keeps_memory_cache(monkeypatch):
    monkeypatch.setitem(sys.modules, "pentool.modules.scanner.tech_cache", None)
    profile = {"language": "Ruby"}
    td.cache_tech_profile("ruby.test", profile)
    assert td.get_cached_tech("http://ruby.test/") is profile


def test_cache_tech_profile_persist_exception_keeps_memory_cache(monkeypatch):
    class _Broken(_StubTechCache):
        def set(self, host, profile):
            raise RuntimeError("disk full")

    monkeypatch.setattr("pentool.modules.scanner.tech_cache.TechCache", _Broken)
    profile = {"language": "Java"}
    td.cache_tech_profile("java.test", profile)
    assert td.get_cached_tech("http://java.test/") is profile


# ── run_fingerprint ───────────────────────────────────────────────────────────


async def test_run_fingerprint_success(monkeypatch):
    pytest.importorskip("pentool.modules.scanner.fingerprint", reason="PRO tree not checked out")
    seen = {}

    class _StubFingerprinter:
        async def fingerprint(self, url, http_client):
            seen["url"] = url
            seen["client"] = http_client
            return {"language": "PHP"}

    monkeypatch.setattr("pentool.modules.scanner.fingerprint.TechFingerprinter", _StubFingerprinter)
    client = object()
    assert await td.run_fingerprint("http://x.test/", client) == {"language": "PHP"}
    assert seen == {"url": "http://x.test/", "client": client}


async def test_run_fingerprint_import_error_returns_none(monkeypatch):
    monkeypatch.setitem(sys.modules, "pentool.modules.scanner.fingerprint", None)
    assert await td.run_fingerprint("http://x.test/", object()) is None


async def test_run_fingerprint_exception_returns_none(monkeypatch):
    pytest.importorskip("pentool.modules.scanner.fingerprint", reason="PRO tree not checked out")

    class _Boom:
        async def fingerprint(self, url, http_client):
            raise RuntimeError("probe failed")

    monkeypatch.setattr("pentool.modules.scanner.fingerprint.TechFingerprinter", _Boom)
    assert await td.run_fingerprint("http://x.test/", object()) is None


# ── detect_tech: HTTP path, cache and profile shape ───────────────────────────


@pytest.mark.asyncio
async def test_detect_tech_http_failure_returns_empty_profile_and_caches(monkeypatch):
    url = "http://target.test/"
    calls = _install_fake_aiohttp(monkeypatch, {url: RuntimeError("connection refused")})
    result = await td.detect_tech(url)
    assert result["language"] is None
    assert result["waf"] is False
    assert result["details"]["status"] is None
    assert len(calls) == 1

    # Cached: a second call returns the same dict without any HTTP request.
    second_calls = _install_fake_aiohttp(monkeypatch, {})
    assert await td.detect_tech(url) is result
    assert second_calls == []


@pytest.mark.asyncio
async def test_detect_tech_force_bypasses_cache(monkeypatch):
    _StubTechCache.store = {}
    monkeypatch.setattr("pentool.modules.scanner.tech_cache.TechCache", _StubTechCache)
    td.cache_tech_profile("target.test", {"language": "cached"})

    result, calls = await _detect(monkeypatch, force=False)
    assert result == {"language": "cached"}
    assert calls == []

    fresh, calls = await _detect(monkeypatch, headers={"X-Powered-By": "PHP/8.2"}, force=True)
    assert fresh["language"] == "PHP"
    assert calls[0] == ("GET", "http://target.test/")


@pytest.mark.asyncio
async def test_detect_tech_success_profile_headers_and_details(monkeypatch):
    headers = {
        "Server": "nginx/1.24 (Ubuntu)",
        "X-Powered-By": "PHP/8.2",
        "Via": "cloudflare",
        "CF-Ray": "abc123",
        "Content-Security-Policy": "default-src 'self'",
        "Strict-Transport-Security": "max-age=31536000",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    }
    body = (
        "<html><head><meta name='generator' content='WordPress 6.4'></head>"
        "<body><form action='/api/login'></form><script src='/api/app.json'></script></body></html>"
    )
    cookies = [f"session{i}=abc; path=/" for i in range(7)]
    profile, calls = await _detect(monkeypatch, headers=headers, body=body, cookies=cookies, status=200)

    assert profile["language"] == "PHP"
    assert profile["framework"] is None
    assert profile["cms"] == "WordPress"
    assert profile["server"] == "nginx/1.24 (ubuntu)"
    assert profile["cdn"] == "Cloudflare"
    assert profile["waf"] is True
    assert profile["waf_name"] == "Cloudflare"
    assert profile["generator"] == "wordpress 6.4"
    assert profile["os"] == "Ubuntu"
    assert profile["security_headers"]["content-security-policy"] == "default-src 'self'"
    assert profile["security_headers"]["x-frame-options"] == "DENY"
    assert profile["details"]["status"] == 200
    assert profile["details"]["powered_by"] == "php/8.2"
    assert len(profile["details"]["cookies"]) == 5
    assert profile["details"]["has_forms"] is True
    assert profile["details"]["has_api"] is True
    assert profile["details"]["has_csp"] is True
    assert profile["details"]["has_hsts"] is True
    assert ("GET", "http://target.test/wp-json/wp/v2/") in calls
    assert ("POST", "http://target.test/graphql") in calls


# ── language detection branches ───────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        ({"X-Powered-By": "PHP/8.1"}, "", "PHP"),
        ({"X-Powered-By": "ASP.NET"}, "", "C#"),
        ({"Server": "Apache-Coyote"}, "jsessionid=abc", "Java"),
        ({"X-Powered-By": "Python/3.12"}, "", "Python"),
        ({"X-Powered-By": "Ruby"}, "", "Ruby"),
        ({"X-Powered-By": "Express"}, "express", "JS/Node"),
        ({"X-Powered-By": "go-http"}, "", "Go"),
        ({"Server": "actix-web"}, "", "Rust"),
        ({"X-Powered-By": "Perl"}, "", "Perl"),
        ({"X-Powered-By": "Haskell"}, "", "Haskell"),
        ({"Server": "scala-http"}, "", "Scala"),
        ({"X-Powered-By": "Elixir"}, "", "Elixir"),
        ({"X-Powered-By": "Swift"}, "", "Swift"),
        ({"X-Powered-By": "Kotlin"}, "", "Kotlin"),
        ({"Server": "nginx/1.2"}, "", "Unknown"),
        ({}, "", None),
    ],
)
async def test_detect_tech_language_branches(monkeypatch, headers, body, expected):
    profile, _ = await _detect(monkeypatch, headers=headers, body=body)
    assert profile["language"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        ({"X-Powered-By": "laravel"}, "", "Laravel"),
        ({"X-Powered-By": "symfony"}, "", "Symfony"),
        ({"X-Powered-By": "django"}, "", "Django"),
        ({"X-Powered-By": "flask"}, "", "Flask"),
        ({"X-Powered-By": "spring-boot"}, "", "Spring"),
        ({"Server": ".NET"}, "", "ASP.NET"),
        ({"X-Powered-By": "rails"}, "", "Rails"),
        ({}, "express", "Express"),
        ({"X-Powered-By": "gin"}, "", "Gin"),
        ({"Server": "actix-web"}, "", "Actix"),
    ],
)
async def test_detect_tech_framework_branches(monkeypatch, headers, body, expected):
    profile, _ = await _detect(monkeypatch, headers=headers, body=body)
    assert profile["framework"] == expected


# ── CMS / database / SPA / frontend / CSS branches ────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("<link href='/wp-content/x.css'>", "WordPress"),
        ("<script src='drupal.js'>", "Drupal"),
        ("<div class='joomla'>", "Joomla"),
        ("<p>magento store</p>", "Magento"),
        ("<p>shopify</p>", "Shopify"),
        ("<p>squarespace</p>", "Squarespace"),
    ],
)
async def test_fingerprint_from_html_cms_branches(body, expected):
    profile = await td.fingerprint_from_html("http://x.test/", body)
    assert profile is not None
    assert profile["cms"] == expected


@pytest.mark.asyncio
async def test_detect_tech_wix_requires_server_header(monkeypatch):
    profile, _ = await _detect(monkeypatch, headers={"Server": "Wix"}, body="wix site")
    assert profile["cms"] == "Wix"
    profile2, _ = await _detect(monkeypatch, headers={"Server": "nginx"}, body="wix site", force=True)
    assert profile2["cms"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("mysql", "MySQL"),
        ("postgresql", "PostgreSQL"),
        ("sqlite", "SQLite"),
        ("sql server", "MSSQL"),
        ("oracle", "Oracle"),
        ("mongodb", "MongoDB"),
    ],
)
async def test_detect_tech_database_branches(monkeypatch, body, expected):
    profile, _ = await _detect(monkeypatch, body=body)
    assert profile["database"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("<div id='react-root'>", "React"),
        ("<div id='vue-app'>", "Vue"),
        ("<div ng-app='angular'>", "Angular"),
        ("<script src='/_next/static/x.js'>", "Next.js"),
        ("<div data-nuxt>", "Nuxt"),
    ],
)
async def test_fingerprint_from_html_spa_branches(body, expected):
    profile = await td.fingerprint_from_html("http://x.test/", body)
    assert profile is not None
    assert profile["spa"] == expected


@pytest.mark.asyncio
async def test_fingerprint_from_html_frontend_and_css_branches():
    body = (
        "jquery-3.7.1 htmx alpine.js x-data stimulus turbo livewire hyperscript "
        "bootstrap tailwind materialize bulma foundation"
    )
    profile = await td.fingerprint_from_html("http://x.test/", body)
    assert profile is not None
    assert profile["frontend_js"] == [
        "jQuery",
        "HTMX",
        "Alpine.js",
        "Stimulus",
        "Turbo",
        "Livewire",
        "Hyperscript",
    ]
    assert profile["css_framework"] == ["Bootstrap", "Tailwind", "Materialize", "Bulma", "Foundation"]


# ── CDN / OS / auth / WAF branches ────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"CF-Ray": "abc"}, "Cloudflare"),
        ({"Server": "cloudfront"}, "CloudFront"),
        ({"Via": "fastly"}, "Fastly"),
        ({"Via": "akamai"}, "Akamai"),
        ({"Server": "stackpath"}, "StackPath"),
        ({"Via": "keycdn"}, "KeyCDN"),
    ],
)
async def test_detect_tech_cdn_branches(monkeypatch, headers, expected):
    profile, _ = await _detect(monkeypatch, headers=headers)
    assert profile["cdn"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Server": "nginx (Ubuntu)"}, "Ubuntu"),
        ({"Server": "Debian"}, "Debian"),
        ({"Server": "CentOS"}, "CentOS/RHEL"),
        ({"Server": "Alpine"}, "Alpine Linux"),
        ({"Server": "Microsoft-IIS/10.0"}, "Windows Server"),
        ({"Server": "FreeBSD"}, "FreeBSD"),
        ({"Server": "Amazon Linux"}, "Amazon Linux"),
    ],
)
async def test_detect_tech_os_branches(monkeypatch, headers, expected):
    profile, _ = await _detect(monkeypatch, headers=headers)
    assert profile["os"] == expected


@pytest.mark.asyncio
async def test_detect_tech_auth_methods(monkeypatch):
    cookies = ["sessionid=1", "csrftoken=2", "jwt=3", "oidc=4", "remember_me=5"]
    headers = {"Authorization": "Bearer abc", "WWW-Authenticate": "Basic realm=x"}
    profile, _ = await _detect(monkeypatch, headers=headers, cookies=cookies)
    assert profile["auth_methods"] == [
        "Session",
        "CSRF Token",
        "JWT",
        "OIDC",
        "Remember Me",
        "HTTP Auth (Basic realm=x)",
    ]
    assert len(profile["details"]["cookies"]) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        ({"Server": "cloudflare"}, "", "Cloudflare"),
        ({}, "sucuri", "Sucuri"),
        ({}, "akamai", "Akamai"),
        ({}, "imperva", "Imperva / Incapsula"),
        ({}, "f5 bigip", "F5 BIG-IP ASM"),
        ({}, "modsecurity", "ModSecurity"),
        ({}, "aws waf", "AWS WAF"),
        ({}, "barracuda", "Barracuda WAF"),
        ({}, "fortinet", "Fortinet FortiWeb"),
        ({}, "cwatch", "Comodo WAF"),
        ({}, "sitelock", "SiteLock"),
        ({}, "stackpath", "StackPath"),
        ({}, "azure waf", "Azure WAF"),
        ({"X-Sucuri-Id": "1"}, "", "Sucuri"),
        ({"CF-Ray": "abc"}, "", "Cloudflare"),
    ],
)
async def test_detect_tech_waf_signatures(monkeypatch, headers, body, expected):
    profile, _ = await _detect(monkeypatch, headers=headers, body=body)
    assert profile["waf"] is True
    assert profile["waf_name"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("Attention Required!", "Cloudflare (blocked)"),
        ("your request has been blocked", "Generic WAF (blocked)"),
        ("reference #deadbeef12", "Generic WAF (blocked)"),
    ],
)
async def test_detect_tech_waf_block_pages(monkeypatch, body, expected):
    profile, _ = await _detect(monkeypatch, body=body)
    assert profile["waf"] is True
    assert profile["waf_name"] == expected


# ── WordPress / GraphQL / JS-render probes ────────────────────────────────────


@pytest.mark.asyncio
async def test_detect_tech_wordpress_wp_json_probe(monkeypatch):
    url = "http://target.test/"
    extra = {
        url + "wp-json/wp/v2/": _FakeResponse(200, json_data={"namespaces": ["wp/v2", "wc/v3"]}),
        url + "graphql": _FakeResponse(200, json_data={"data": {"__schema": {"types": []}}}),
    }
    profile, calls = await _detect(monkeypatch, body="<link href='/wp-content/a.css'>", extra=extra)
    assert profile["cms"] == "WordPress"
    assert profile["wp_version"] == "WP API (['wp/v2', 'wc/v3'])"
    assert profile["details"]["wp_version_source"] == "WP API (['wp/v2', 'wc/v3'])"
    assert profile["graphql"] is True
    assert ("POST", url + "graphql") in calls


@pytest.mark.asyncio
async def test_detect_tech_wordpress_readme_fallback(monkeypatch):
    url = "http://target.test/"
    extra = {url + "readme.html": _FakeResponse(200, text_body="<h1>WordPress 6.4.2</h1>")}
    profile, _ = await _detect(monkeypatch, body="wp-content", extra=extra)
    assert profile["wp_version"] == "6.4.2"


@pytest.mark.asyncio
async def test_detect_tech_wordpress_probes_swallow_errors(monkeypatch):
    url = "http://target.test/"
    extra = {
        url + "wp-json/wp/v2/": RuntimeError("wp-json down"),
        url + "readme.html": RuntimeError("readme down"),
        url + "graphql": RuntimeError("graphql down"),
    }
    profile, _ = await _detect(monkeypatch, body="wp-content", extra=extra)
    assert profile["wp_version"] is None
    assert profile["graphql"] is None


@pytest.mark.asyncio
async def test_detect_tech_graphql_fallback_path(monkeypatch):
    url = "http://target.test/"
    extra = {url + "api/graphql": _FakeResponse(200, json_data={"data": {"__schema": {"types": []}}})}
    profile, calls = await _detect(monkeypatch, extra=extra)
    assert profile["graphql"] is True
    assert ("POST", url + "api/graphql") in calls
    assert ("POST", url + "graphql") in calls


async def _detect_spa(monkeypatch, js_render=True):
    return await _detect(monkeypatch, body="<div id='react-root'>", js_render=js_render)


@pytest.mark.asyncio
async def test_detect_tech_js_render_via_lightpanda(monkeypatch):
    import pentool.utils.lightpanda as lp

    async def _fetch(url, timeout=20.0):
        return "<html>rendered by lightpanda</html>"

    monkeypatch.setattr(lp, "is_lightpanda_available", lambda: True)
    monkeypatch.setattr(lp, "lightpanda_fetch_html", _fetch)
    profile, _ = await _detect_spa(monkeypatch)
    assert profile["spa"] == "React"
    assert profile["details"]["js_rendered"] is True


@pytest.mark.asyncio
async def test_detect_tech_js_render_spider_fallback(monkeypatch):
    import pentool.api.spider_api as spider_api
    import pentool.utils.lightpanda as lp

    async def _boom(url, timeout=20.0):
        raise RuntimeError("lightpanda crashed")

    class _StubSpider:
        def __init__(self, *args, **kwargs):
            pass

        async def crawl(self, url, **kwargs):
            return types.SimpleNamespace(pages=["<html>rendered by spider</html>"])

    monkeypatch.setattr(lp, "is_lightpanda_available", lambda: True)
    monkeypatch.setattr(lp, "lightpanda_fetch_html", _boom)
    monkeypatch.setattr(spider_api, "SpiderAPI", _StubSpider)
    profile, _ = await _detect_spa(monkeypatch)
    assert profile["details"]["js_rendered"] is True


@pytest.mark.asyncio
async def test_detect_tech_js_render_spider_returns_nothing(monkeypatch):
    import pentool.api.spider_api as spider_api
    import pentool.utils.lightpanda as lp

    class _EmptySpider:
        def __init__(self, *args, **kwargs):
            pass

        async def crawl(self, url, **kwargs):
            return types.SimpleNamespace(pages=[])

    monkeypatch.setattr(lp, "is_lightpanda_available", lambda: False)
    monkeypatch.setattr(spider_api, "SpiderAPI", _EmptySpider)
    profile, _ = await _detect_spa(monkeypatch)
    assert profile["details"]["js_rendered"] is False


@pytest.mark.asyncio
async def test_detect_tech_js_render_spider_exception(monkeypatch):
    import pentool.api.spider_api as spider_api
    import pentool.utils.lightpanda as lp

    class _BrokenSpider:
        def __init__(self, *args, **kwargs):
            pass

        async def crawl(self, url, **kwargs):
            raise RuntimeError("spider failed")

    monkeypatch.setattr(lp, "is_lightpanda_available", lambda: False)
    monkeypatch.setattr(spider_api, "SpiderAPI", _BrokenSpider)
    profile, _ = await _detect_spa(monkeypatch)
    assert profile["details"]["js_rendered"] is False


@pytest.mark.asyncio
async def test_detect_tech_js_render_probe_exception_is_swallowed(monkeypatch):
    async def _boom(url):
        raise RuntimeError("render probe failed")

    monkeypatch.setattr(td, "_js_render_probe", _boom)
    profile, _ = await _detect_spa(monkeypatch)
    assert profile["details"]["js_rendered"] is False


@pytest.mark.asyncio
async def test_detect_tech_js_render_skipped_without_spa(monkeypatch):
    import pentool.utils.lightpanda as lp

    monkeypatch.setattr(lp, "is_lightpanda_available", lambda: True)
    profile, _ = await _detect(monkeypatch, body="plain html", js_render=True)
    assert profile["spa"] is None
    assert profile["details"]["js_rendered"] is False
