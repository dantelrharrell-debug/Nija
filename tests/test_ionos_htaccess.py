"""Offline checks of the generated IONOS .htaccess (routing status codes and security headers)."""
import base64
import hashlib
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops/website/ionos"))

import build_htaccess  # noqa: E402

HTACCESS = (ROOT / "ops/website/ionos/.htaccess").read_text(encoding="utf-8")
ROUTE_RULES = [re.compile(m) for m in re.findall(r"^  RewriteRule (\^\S+\$) index\.html \[L\]$", HTACCESS, re.M)]


def served_as_app(path: str) -> bool:
    relative = path.lstrip("/")
    return relative == "" or any(rule.match(relative) for rule in ROUTE_RULES)


class IonosHtaccessRoutingTests(unittest.TestCase):
    def test_public_and_private_app_routes_are_served(self):
        for path in ("/", "/pricing", "/pricing/", "/academy", "/academy/courses", "/trading-foundations",
                     "/trading-iq-challenge", "/founding-waitlist", "/merch", "/privacy-policy", "/apply",
                     "/academy/ages-5-8", "/academy/ages-66-plus/certificate", "/academy/ages-9-12/lesson/12",
                     "/legal/privacy", "/admin", "/dashboard", "/course-access", "/academy/dashboard"):
            with self.subTest(path=path):
                self.assertTrue(served_as_app(path))

    def test_unknown_paths_fall_through_to_404(self):
        for path in ("/this-does-not-exist", "/a/b/c", "/academy/ages-99-100", "/academy/courses/x",
                     "/pricingx", "/xpricing", "/academy/ages-5-8/lesson/abc", "/wp-login.php", "/.env",
                     "/legal/../../etc/passwd"):
            with self.subTest(path=path):
                self.assertFalse(served_as_app(path))

    def test_only_canonical_lowercase_paths_get_200(self):
        self.assertTrue(served_as_app("/legal/privacy"))
        self.assertTrue(served_as_app("/legal/risk-disclosure"))
        for path in ("/legal/foo", "/legal/termsx", "/Pricing", "/legal/Privacy", "/ACADEMY/Ages-5-8", "/academy/Ages-5-8/lesson/1"):
            self.assertFalse(served_as_app(path), path)

    def test_ionos_backend_and_font_paths_bypass_route_rules(self):
        bypass = HTACCESS.index("  RewriteRule ^\\.sfs - [L]")
        first_route = HTACCESS.index(" index.html [L]")
        self.assertLess(bypass, first_route)

    def test_404_keeps_app_shell_and_status(self):
        self.assertIn("ErrorDocument 404 /index.html", HTACCESS)
        self.assertRegex(HTACCESS, r"RewriteCond %\{REQUEST_FILENAME\} -f \[OR\]\n  RewriteCond %\{REQUEST_FILENAME\} -d")


class IonosHtaccessHeaderTests(unittest.TestCase):
    def csp(self):
        match = re.search(r'Header always set Content-Security-Policy-Report-Only "([^"]+)"', HTACCESS)
        self.assertIsNotNone(match, "CSP must ship as Report-Only until browser evidence is reviewed")
        return dict(d.strip().split(" ", 1) for d in match.group(1).split(";"))

    def test_hsts_starts_with_short_max_age_and_no_preload(self):
        self.assertIn('Header always set Strict-Transport-Security "max-age=300"', HTACCESS)
        self.assertNotIn("preload", HTACCESS)
        self.assertNotIn("includeSubDomains", HTACCESS)

    def test_csp_policy_text_denies_framing_plugins_and_eval(self):
        """Policy content only: Report-Only enforces none of these until the separately approved enforcing stage."""
        csp = self.csp()
        self.assertEqual(csp["frame-ancestors"], "'none'")
        self.assertEqual(csp["object-src"], "'none'")
        self.assertEqual(csp["base-uri"], "'self'")
        self.assertNotIn("unsafe-eval", csp["script-src"])
        self.assertNotIn("unsafe-inline", csp["script-src"])
        self.assertEqual(len(re.findall(r"'sha256-[A-Za-z0-9+/=]{44}'", csp["script-src"])), 3)


class IonosHtaccessBuilderTests(unittest.TestCase):
    def test_inline_hashes_skip_json_ld_and_external_scripts(self):
        html = ('<script type="application/ld+json">{"a":1}</script><script>x()</script>'
                '<script type="module" src="./a.js"></script>')
        digest = base64.b64encode(hashlib.sha256(b"x()").digest()).decode("ascii")
        self.assertEqual(build_htaccess.inline_script_hashes(html), [f"'sha256-{digest}'"])

    def test_unreviewed_dynamic_segment_is_rejected(self):
        bundle = 'path:"/academy/:ageGroup" "/academy/ages-5-8" path:"/user/:id"'
        with self.assertRaisesRegex(ValueError, ":id"):
            build_htaccess.route_patterns(bundle)

    def test_regex_route_placeholder_is_not_allowlisted(self):
        bundle = 'path:"/:l([a-z0-9])" path:"/about" "/academy/ages-5-8"'
        self.assertEqual(build_htaccess.route_patterns(bundle), ["about"])


if __name__ == "__main__":
    unittest.main()
