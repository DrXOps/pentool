"""Unit tests: tui/screens/target/screen.py — _format_tech_profile helper.

The helper turns a TechProfile dict (new nested format) or the legacy flat
boolean flags into the short one-line string shown in the Target tree leaf and
in the Details panel. Formatting order matters to the UI, so it is pinned here.
"""

from __future__ import annotations

from pentool.tui.screens.target.screen import _format_tech_profile


class TestFormatTechProfile:
    def test_empty_and_unknown_only_profile_is_empty(self) -> None:
        assert _format_tech_profile({}) == ""
        assert _format_tech_profile({"language": "Unknown", "waf": {"detected": False}}) == ""

    def test_waf_dict_detected(self) -> None:
        assert _format_tech_profile({"waf": {"detected": True, "name": "Cloudflare"}}) == "WAF: Cloudflare"
        assert _format_tech_profile({"waf": {"detected": True}}) == "WAF: ?"

    def test_waf_legacy_boolean(self) -> None:
        assert _format_tech_profile({"waf": True, "waf_name": "ModSecurity"}) == "WAF: ModSecurity"
        assert _format_tech_profile({"waf": True}) == "WAF"
        assert _format_tech_profile({"waf": False, "waf_name": "Ignored"}) == ""

    def test_language_new_format_and_legacy_flags(self) -> None:
        assert _format_tech_profile({"language": "PHP"}) == "PHP"
        assert _format_tech_profile({"is_php": True}) == "PHP"
        # the legacy flag does not duplicate an already-listed language
        assert _format_tech_profile({"language": "PHP", "is_php": True}) == "PHP"
        legacy = {
            "is_java": True,
            "is_dotnet": True,
            "is_nodejs": True,
            "is_python": True,
            "is_golang": True,
            "is_ruby": True,
        }
        assert _format_tech_profile(legacy) == "Java | .NET | Node.js | Python | Go | Ruby"

    def test_framework_new_and_legacy(self) -> None:
        assert _format_tech_profile({"framework": "Laravel"}) == "Laravel"
        legacy = {
            "is_django": True,
            "is_flask": True,
            "is_laravel": True,
            "is_rails": True,
            "is_spring": True,
            "is_express": True,
        }
        assert _format_tech_profile(legacy) == "Django | Flask | Laravel | Rails | Spring | Express"
        assert _format_tech_profile({"framework": "Laravel", "is_laravel": True}) == "Laravel"

    def test_cms_cdn_spa(self) -> None:
        profile = {"cms": "WordPress", "cdn": "Cloudflare", "spa": "React"}
        assert _format_tech_profile(profile) == "WordPress | CDN:Cloudflare | React"

    def test_frontend_js_and_css_framework_list_and_string(self) -> None:
        assert _format_tech_profile({"frontend_js": ["jQuery", "HTMX"]}) == "jQuery | HTMX"
        assert _format_tech_profile({"frontend_js": "Vue"}) == "Vue"
        assert _format_tech_profile({"frontend_js": "   "}) == ""
        assert _format_tech_profile({"css_framework": ["Bootstrap"]}) == "Bootstrap"
        assert _format_tech_profile({"css_framework": "Tailwind"}) == "Tailwind"
        assert _format_tech_profile({"css_framework": "  "}) == ""
        assert _format_tech_profile({"frontend_js": None, "css_framework": None}) == ""

    def test_os_and_auth_methods(self) -> None:
        assert _format_tech_profile({"os": "Linux", "os_type": "Windows"}) == "Linux"
        assert _format_tech_profile({"os_type": "Windows"}) == "Windows"
        assert _format_tech_profile({"auth_methods": ["Session", "CSRF", "JWT", "OAuth"]}) == "Auth:Session,CSRF,JWT"
        assert _format_tech_profile({"auth_methods": "Session, CSRF"}) == "Auth:Session, CSRF"
        assert _format_tech_profile({"auth_methods": []}) == ""
        assert _format_tech_profile({"auth_methods": "  "}) == ""
        assert _format_tech_profile({"auth_methods": None}) == ""

    def test_server_header_precedence_and_dedup(self) -> None:
        assert _format_tech_profile({"server_header": "nginx"}) == "nginx"
        assert _format_tech_profile({"powered_by": "Express"}) == "Express"
        assert _format_tech_profile({"server": "Apache"}) == "Apache"
        assert _format_tech_profile({"server_header": "nginx", "powered_by": "PHP", "server": "Apache"}) == "nginx"
        assert _format_tech_profile({"language": "PHP", "server_header": "PHP"}) == "PHP"

    def test_full_profile_keeps_documented_order(self) -> None:
        profile = {
            "waf": {"detected": True, "name": "Cloudflare"},
            "language": "PHP",
            "is_php": True,
            "framework": "Laravel",
            "is_laravel": True,
            "cms": "WordPress",
            "cdn": "Akamai",
            "spa": "Vue",
            "frontend_js": ["jQuery"],
            "css_framework": ["Bootstrap"],
            "os": "Linux",
            "auth_methods": ["Session"],
            "server_header": "nginx",
        }
        expected = (
            "WAF: Cloudflare | PHP | Laravel | WordPress | CDN:Akamai | Vue | "
            "jQuery | Bootstrap | Linux | Auth:Session | nginx"
        )
        assert _format_tech_profile(profile) == expected
