"""Build the IONOS ``.htaccess`` for the deployed nijaaitrading.com single-page app.

The deployed site is a Vite/React bundle. IONOS currently answers every unknown path with
``index.html`` and HTTP 200 (soft 404). This builder derives the public route allowlist from the
deployed bundle itself, so only routes the router actually serves get the app shell with 200; every
other path gets the same shell with HTTP 404 (the app renders its own noindex "Page not found" view).

It also pins the executable inline ``<script>`` blocks of the deployed ``index.html`` by SHA-256 for
the Content-Security-Policy, so the policy must be rebuilt whenever ``index.html`` changes.

Usage::

    python ops/website/ionos/build_htaccess.py --index index.html --bundle assets/index-XXXX.js \
        --out ops/website/ionos/.htaccess
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import re
from pathlib import Path
from typing import Iterable

HSTS_MAX_AGE_SECONDS = 300
CSP_HEADER = "Content-Security-Policy-Report-Only"

GOOGLE_TAG_SCRIPT = ("https://www.googletagmanager.com", "https://www.googleadservices.com",
                     "https://googleads.g.doubleclick.net")
GOOGLE_TAG_CONNECT = ("https://*.google-analytics.com", "https://*.analytics.google.com",
                      "https://*.googletagmanager.com", "https://www.google.com",
                      "https://googleads.g.doubleclick.net", "https://www.googleadservices.com")
GOOGLE_TAG_IMG = GOOGLE_TAG_CONNECT + ("https://www.google.com.au", "https://*.g.doubleclick.net")
GOOGLE_TAG_FRAME = ("https://www.googletagmanager.com", "https://td.doubleclick.net")
PRINTFUL_IMAGES = ("https://cdn.printful.me",)
# Admin-only CallingSystem/OutreachCenter pages probe this Render health endpoint from the browser.
BROWSER_API_ORIGINS = ("https://nija-trading-bot-n7dh.onrender.com",)

_ROUTE_RE = re.compile(r'path:"(/[^"]*)"')
_AGE_GROUP_RE = re.compile(r'"/academy/(ages-[0-9a-z-]+)"')
_SCRIPT_RE = re.compile(r"<script([^>]*)>(.*?)</script>", re.S | re.I)
_EXECUTABLE_TYPES = ("", "text/javascript", "application/javascript", "module")


def _literal(text: str) -> str:
    return re.escape(text).replace("\\-", "-")


def inline_script_hashes(index_html: str) -> list[str]:
    """Return CSP ``sha256-`` sources for every executable inline script, in document order."""
    hashes = []
    for attrs, body in _SCRIPT_RE.findall(index_html):
        if re.search(r"\bsrc\s*=", attrs, re.I):
            continue
        type_match = re.search(r'\btype\s*=\s*"([^"]*)"', attrs, re.I)
        if (type_match.group(1).strip().lower() if type_match else "") not in _EXECUTABLE_TYPES:
            continue
        digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")
        hashes.append(f"'sha256-{digest}'")
    return hashes


def route_patterns(bundle_js: str) -> list[str]:
    """Translate the bundle's router paths into anchored Apache/PCRE patterns (no leading slash)."""
    age_groups = sorted(set(_AGE_GROUP_RE.findall(bundle_js)))
    if not age_groups:
        raise ValueError("no /academy/ages-* slugs found in the bundle")
    params = {
        ":ageGroup": "(?:" + "|".join(_literal(a) for a in age_groups) + ")",
        ":lessonIndex": "[0-9]{1,3}",
        # /legal/:type keys in Policies-*.js; any other value falls back to Terms, so it is not a page.
        ":type": "(?:terms|privacy|terms-of-service|privacy-policy|risk-disclosure|cancellation-policy)",
    }
    patterns = set()
    for path in sorted(set(_ROUTE_RE.findall(bundle_js))):
        if path in ("/", "/*") or "(" in path:
            # "/" is served by DirectoryIndex; "/:l([a-z0-9])" never matches in react-router v7
            # because the parentheses are escaped literals there.
            continue
        segments = []
        for segment in path.strip("/").split("/"):
            if segment.startswith(":"):
                if segment not in params:
                    raise ValueError(f"unreviewed dynamic route segment {segment!r} in {path!r}")
                segments.append(params[segment])
            else:
                segments.append(_literal(segment))
        patterns.add("/".join(segments))
    return sorted(patterns)


def content_security_policy(script_hashes: Iterable[str]) -> str:
    """Policy for the deployed app: same-origin app/API/fonts plus the Google tag it loads."""
    directives = [
        ("default-src", ("'self'",)),
        ("script-src", ("'self'", *script_hashes, *GOOGLE_TAG_SCRIPT)),
        ("style-src", ("'self'", "'unsafe-inline'")),
        ("img-src", ("'self'", "data:", "blob:", *PRINTFUL_IMAGES, *GOOGLE_TAG_IMG)),
        ("font-src", ("'self'", "data:")),
        ("media-src", ("'self'", "blob:")),
        ("connect-src", ("'self'", *BROWSER_API_ORIGINS, *GOOGLE_TAG_CONNECT)),
        ("frame-src", GOOGLE_TAG_FRAME),
        ("object-src", ("'none'",)),
        ("base-uri", ("'self'",)),
        ("form-action", ("'self'",)),
        ("frame-ancestors", ("'none'",)),
    ]
    return "; ".join(f"{name} {' '.join(values)}" for name, values in directives)


def build_htaccess(index_html: str, bundle_js: str, bundle_name: str, csp_header: str = CSP_HEADER) -> str:
    """Render the complete ``.htaccess`` text."""
    hashes = inline_script_hashes(index_html)
    index_sha = hashlib.sha256(index_html.encode("utf-8")).hexdigest()
    routes = route_patterns(bundle_js)
    lines = [
        "# Generated by ops/website/ionos/build_htaccess.py. Do not edit by hand; rebuild instead.",
        f"# index.html sha256 {index_sha}; bundle {bundle_name}; {len(routes)} routes; "
        f"{len(hashes)} inline scripts",
        "",
        "<IfModule mod_headers.c>",
        f'  Header always set Strict-Transport-Security "max-age={HSTS_MAX_AGE_SECONDS}"',
        "  # CSP sha256 sources are public digests of public inline scripts, not credentials.",
        "  # pragma: allowlist nextline secret",
        f'  Header always set {csp_header} "{content_security_policy(hashes)}"',
        "</IfModule>",
        "",
        "ErrorDocument 404 /index.html",
        "",
        "<IfModule mod_rewrite.c>",
        "  RewriteEngine On",
        "  RewriteBase /",
        "  RewriteRule ^index\\.html$ - [L]",
        "  RewriteCond %{REQUEST_FILENAME} -f [OR]",
        "  RewriteCond %{REQUEST_FILENAME} -d",
        "  RewriteRule ^ - [L]",
        "  RewriteRule ^\\.sfs - [L]",
    ]
    # Case-sensitive on purpose: the app's slug and policy lookups are case-sensitive, so only canonical
    # lowercase paths get 200; other casings still render via ErrorDocument but return 404.
    lines += [f"  RewriteRule ^{pattern}/?$ index.html [L]" for pattern in routes]
    lines += ["</IfModule>", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--enforce-csp", action="store_true",
                        help="emit Content-Security-Policy instead of the Report-Only header")
    args = parser.parse_args()
    header = "Content-Security-Policy" if args.enforce_csp else CSP_HEADER
    text = build_htaccess(args.index.read_text(encoding="utf-8"), args.bundle.read_text(encoding="utf-8"),
                          args.bundle.name, header)
    args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
